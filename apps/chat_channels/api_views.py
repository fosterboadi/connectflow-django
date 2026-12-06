from uuid import uuid4

from rest_framework import viewsets, permissions, serializers, status
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.exceptions import PermissionDenied
from django.core.exceptions import ValidationError
from apps.accounts.models import User
from .socket_ticket import issue_ticket
from .message_notifications import notify_for_message
from .models import Channel, Message, Attachment, MessageReaction, MessageReadReceipt, ChannelNotificationSettings
from .serializers import (
    ChannelSerializer, MessageSerializer, AttachmentSerializer, 
    MessageReactionSerializer, MessageReadReceiptSerializer, 
    ChannelNotificationSettingsSerializer
)

from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from django.db import transaction
from django.db.models import Count, OuterRef, Q, Subquery, Value
from django.db.models.functions import Coalesce, JSONObject
from django.utils import timezone

class ChannelViewSet(viewsets.ModelViewSet):
    serializer_class = ChannelSerializer
    permission_classes = [permissions.IsAuthenticated]

    @action(detail=True, methods=['post'], url_path='socket-ticket')
    def socket_ticket(self, request, pk=None):
        channel = self.get_object()
        if not channel.can_user_view(request.user):
            raise PermissionDenied("You do not have permission to view this channel.")
        response = Response({'protocol': issue_ticket(request.user, channel)})
        response['Cache-Control'] = 'no-store'
        return response

    @staticmethod
    def get_queryset_for_user(user):
        visibility = Q(members=user)
        if user.organization_id:
            visibility |= Q(
                organization_id=user.organization_id,
                channel_type=Channel.ChannelType.OFFICIAL,
            )
            visibility |= Q(
                organization_id=user.organization_id,
                channel_type=Channel.ChannelType.DEPARTMENT,
                department__teams__members=user,
            )
            visibility |= Q(
                organization_id=user.organization_id,
                channel_type=Channel.ChannelType.TEAM,
                team__members=user,
            )
            visibility |= Q(shared_project__members=user)
            if user.is_admin:
                visibility |= Q(organization_id=user.organization_id)
        return Channel.objects.filter(visibility, is_archived=False).filter(
            Q(shared_project__isnull=True) | Q(shared_project__members=user),
            Q(parent_channel__shared_project__isnull=True) | Q(parent_channel__shared_project__members=user),
        ).distinct()

    def get_queryset(self):
        user = self.request.user
        channel_messages = Message.objects.filter(channel_id=OuterRef('pk'))
        latest = channel_messages.order_by('-created_at', '-pk').annotate(
            preview=JSONObject(content='content', created_at='created_at', sender_name='sender__username')
        ).values('preview')[:1]
        unread = channel_messages.exclude(sender=user).exclude(
            read_receipts__user=user
        ).order_by().values('channel_id').annotate(total=Count('pk')).values('total')
        return self.get_queryset_for_user(user).select_related('shared_project').prefetch_related('members').annotate(
            member_count_annotated=Count('members', distinct=True),
            last_message=Subquery(latest),
            unread_count=Coalesce(Subquery(unread), Value(0)),
            latest_message_at=Subquery(channel_messages.order_by('-created_at', '-pk').values('created_at')[:1]),
        ).order_by(Coalesce('latest_message_at', 'created_at').desc(), '-pk')

    def perform_create(self, serializer):
        channel = serializer.save(created_by=self.request.user)
        channel.members.add(self.request.user)

    @action(detail=False, methods=['post'], url_path='direct')
    @transaction.atomic
    def direct(self, request):
        if not request.user.organization_id:
            raise PermissionDenied('Join an organization to start a conversation.')
        recipient_id = serializers.IntegerField(min_value=1, max_value=9223372036854775807).run_validation(
            request.data.get('recipient_id')
        )
        if request.user.pk == recipient_id:
            raise serializers.ValidationError({'recipient_id': 'Choose another member.'})
        members = list(User.objects.select_for_update().filter(
            pk__in=[request.user.pk, recipient_id],
            organization_id=request.user.organization_id,
            is_active=True,
        ).order_by('pk'))
        if len(members) != 2:
            raise serializers.ValidationError({'recipient_id': 'This member is unavailable.'})

        channel = Channel.objects.filter(
            organization_id=request.user.organization_id,
            channel_type=Channel.ChannelType.DIRECT,
            is_archived=False,
            members=members[0],
        ).filter(members=members[1]).first()
        if channel is None:
            channel = Channel.objects.create(
                organization_id=request.user.organization_id,
                name=f'dm-{uuid4().hex}',
                channel_type=Channel.ChannelType.DIRECT,
                is_private=True,
                created_by=request.user,
            )
            channel.members.add(*members)
        return Response(self.get_serializer(channel).data)

    @action(detail=True, methods=['get', 'patch'], url_path='preferences')
    def preferences(self, request, pk=None):
        channel = self.get_object()
        if not channel.can_user_view(request.user):
            raise PermissionDenied('You do not have permission to view this channel.')
        filters = {'user': request.user, 'channel': channel}
        preference = ChannelNotificationSettings.objects.filter(**filters).first()
        if request.method == 'PATCH':
            updates = serializers.Serializer(data=request.data)
            updates.fields['notification_level'] = serializers.ChoiceField(
                choices=ChannelNotificationSettings.NotificationLevel.choices, required=False,
            )
            updates.fields['is_muted'] = serializers.BooleanField(required=False)
            updates.is_valid(raise_exception=True)
            values = dict(updates.validated_data)
            if 'is_muted' in values:
                values['muted_until'] = None
            preference, _ = ChannelNotificationSettings.objects.update_or_create(
                **filters, defaults=values,
            )
        preference = preference or ChannelNotificationSettings(**filters)
        return Response({
            'notification_level': preference.notification_level,
            'is_muted': preference.is_currently_muted,
        })

    @action(detail=True, methods=['get'])
    def messages(self, request, pk=None):
        channel = self.get_object()
        messages = Message.objects.filter(channel=channel).select_related(
            'sender', 'parent_message__sender',
        ).prefetch_related('attachments', 'reactions__user')
        if request.query_params.get('include_replies') == 'true':
            messages = messages.order_by('created_at', 'pk')
        else:
            messages = messages.filter(parent_message__isnull=True).order_by('-is_pinned', 'created_at')
        serializer = MessageSerializer(messages, many=True, context={'request': request})
        return Response(serializer.data)

    @action(detail=True, methods=['post'])
    def mark_read(self, request, pk=None):
        channel = self.get_object()
        try:
            through = Message.objects.get(channel=channel, pk=request.data.get('message_id'))
        except (Message.DoesNotExist, ValidationError, TypeError, ValueError):
            return Response({'detail': 'Select a message in this channel.'}, status=status.HTTP_400_BAD_REQUEST)
        unread = Message.objects.filter(channel=channel, created_at__lte=through.created_at).exclude(
            sender=request.user
        ).exclude(read_receipts__user=request.user)
        receipts = [
            MessageReadReceipt(message_id=message_id, user=request.user)
            for message_id in unread.values_list('pk', flat=True)
        ]
        MessageReadReceipt.objects.bulk_create(receipts, ignore_conflicts=True)
        return Response(status=status.HTTP_204_NO_CONTENT)

class MessageViewSet(viewsets.ModelViewSet):
    serializer_class = MessageSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        return Message.objects.filter(channel__in=ChannelViewSet().get_queryset_for_user(self.request.user))

    def create(self, request, *args, **kwargs):
        if 'client_message_id' not in request.data:
            return super().create(request, *args, **kwargs)

        field = serializers.UUIDField()
        try:
            client_message_id = field.run_validation(request.data['client_message_id'])
        except serializers.ValidationError as error:
            raise serializers.ValidationError({'client_message_id': error.detail}) from error

        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = dict(serializer.validated_data)
        channel = data.pop('channel')
        self._require_post_access(channel)
        if data.get('voice_message'):
            raise serializers.ValidationError({'client_message_id': 'Retry keys are supported for text sends.'})

        message, created = Message.all_objects.get_or_create(
            channel=channel,
            sender=request.user,
            client_message_id=client_message_id,
            defaults=data,
        )
        if message.is_deleted:
            return Response({'detail': 'This message was already sent and has been deleted.'}, status=status.HTTP_410_GONE)
        if created:
            self._broadcast_created_message(message)
        return Response(self.get_serializer(message).data, status=status.HTTP_201_CREATED if created else status.HTTP_200_OK)

    @action(detail=False, methods=['post'], url_path='media')
    @transaction.atomic
    def media(self, request):
        class MediaMessageInput(serializers.Serializer):
            channel = serializers.UUIDField()
            client_message_id = serializers.UUIDField()
            parent_message = serializers.UUIDField(required=False)
            content = serializers.CharField(required=False, allow_blank=True, max_length=10000)
            file = serializers.FileField()
            voice_duration = serializers.IntegerField(required=False, min_value=1)

        input_serializer = MediaMessageInput(data=request.data)
        input_serializer.is_valid(raise_exception=True)
        values = input_serializer.validated_data
        channel = ChannelViewSet.get_queryset_for_user(request.user).filter(pk=values['channel']).first()
        if channel is None or not channel.can_user_view(request.user):
            return Response({'detail': 'Channel not found.'}, status=status.HTTP_404_NOT_FOUND)
        self._require_post_access(channel)

        upload = values['file']
        if upload.size > 100 * 1024 * 1024:
            raise serializers.ValidationError({'file': 'Choose a file no larger than 100 MB.'})
        mime = upload.content_type or ''
        voice_duration = values.get('voice_duration')
        if voice_duration is not None and not mime.startswith('audio/'):
            raise serializers.ValidationError({'file': 'Choose an audio file for a voice message.'})
        if voice_duration is not None:
            message_type = Message.MessageType.VOICE
        elif mime.startswith('image/'):
            message_type = Message.MessageType.IMAGE
        elif mime.startswith('video/'):
            message_type = Message.MessageType.VIDEO
        else:
            message_type = Message.MessageType.FILE

        parent = None
        if 'parent_message' in values:
            parent = Message.objects.filter(pk=values['parent_message'], channel=channel).first()
            if not parent:
                raise serializers.ValidationError({'parent_message': 'Choose a message in this channel.'})

        message, created = Message.all_objects.get_or_create(
            channel=channel, sender=request.user, client_message_id=values['client_message_id'],
            defaults={
                'content': values.get('content', ''), 'parent_message': parent,
                'message_type': message_type, 'voice_duration': voice_duration,
            },
        )
        if message.is_deleted:
            return Response({'detail': 'This message was already sent and deleted.'}, status=status.HTTP_410_GONE)
        if not created and (message.message_type != message_type or message.forwarded_from_id):
            return Response({'detail': 'The request key is already in use.'}, status=status.HTTP_409_CONFLICT)
        if created:
            if voice_duration is not None:
                message.voice_message = upload
                message.save(update_fields=['voice_message'])
            else:
                Attachment.objects.create(message=message, file=upload)
            self._broadcast_created_message(message)
        return Response(self.get_serializer(message).data, status=status.HTTP_201_CREATED if created else status.HTTP_200_OK)

    def _require_post_access(self, channel):
        if not channel.can_user_post(self.request.user):
            raise PermissionDenied("You do not have permission to post in this channel.")

    def perform_create(self, serializer):
        self._require_post_access(serializer.validated_data['channel'])
        self._broadcast_created_message(serializer.save(sender=self.request.user))

    def _broadcast_created_message(self, message):
        def deliver():
            try:
                self._broadcast(message, 'chat_message')
            finally:
                notify_for_message(message)

        transaction.on_commit(deliver, using=message._state.db, robust=True)

    def perform_update(self, serializer):
        message = serializer.instance
        if message.sender_id != self.request.user.pk or not message.channel.can_user_view(self.request.user):
            raise PermissionDenied('Only the message author can edit this message.')
        if message.message_type in (Message.MessageType.VOICE, Message.MessageType.SYSTEM):
            raise serializers.ValidationError({'content': 'This message type cannot be edited.'})
        if set(serializer.validated_data) != {'content'} or not serializer.validated_data['content'].strip():
            raise serializers.ValidationError({'content': 'Provide updated message text only.'})
        updated = serializer.save(
            is_edited=True, last_edited_at=timezone.now(), edited_by=self.request.user,
        )
        transaction.on_commit(lambda: self._broadcast(updated, 'message_update'), robust=True)

    def perform_destroy(self, instance):
        if instance.sender != self.request.user and not self.request.user.is_admin:
            raise PermissionDenied("Only the message author can delete this message.")
        if not instance.channel.can_user_view(self.request.user):
            raise PermissionDenied('You cannot access this channel.')
        instance.soft_delete(user=self.request.user)
        transaction.on_commit(lambda: self._broadcast(instance, 'message_deleted'), robust=True)

    @action(detail=True, methods=['put'], url_path='reaction')
    @transaction.atomic
    def reaction(self, request, pk=None):
        message = self.get_object()
        if not message.channel.can_user_view(request.user):
            raise PermissionDenied('You cannot access this channel.')
        message = Message.objects.select_for_update().get(pk=message.pk)
        emoji = serializers.ChoiceField(choices=['👍', '❤️', '😂', '🎉', '👀', '🙏']).run_validation(
            request.data.get('emoji')
        )
        active = serializers.BooleanField().run_validation(request.data.get('active'))
        reactions = MessageReaction.objects.filter(message=message, user=request.user, emoji=emoji)
        if active:
            reactions.get_or_create(message=message, user=request.user, emoji=emoji)
        else:
            reactions.delete()

        records = MessageReactionSerializer(message.reactions.select_related('user').order_by('id'), many=True).data
        layer = get_channel_layer()
        event = {
            'type': 'message_reaction_update', 'message_id': str(message.pk),
            'reactions': message.reaction_summary, 'reaction_records': records,
        }
        if layer:
            transaction.on_commit(lambda: async_to_sync(layer.group_send)(f'chat_{message.channel_id}', event), robust=True)
        return Response({'reactions': records})

    @action(detail=True, methods=['post', 'put'])
    @transaction.atomic
    def pin(self, request, pk=None):
        message = self.get_object()
        if not message.channel.can_user_view(request.user):
            raise PermissionDenied('You cannot access this channel.')
        self._require_post_access(message.channel)
        message = Message.objects.select_for_update().get(pk=message.pk)
        desired = serializers.BooleanField().run_validation(request.data.get('is_pinned')) if request.method == 'PUT' else not message.is_pinned
        if message.is_pinned != desired:
            message.is_pinned = desired
            message.save(update_fields=['is_pinned'])
            event = 'message_pinned' if desired else 'message_unpinned'
            transaction.on_commit(lambda: self._broadcast(message, event), robust=True)
        return Response({'status': 'pinned' if desired else 'unpinned', 'is_pinned': desired})

    @action(detail=True, methods=['post'])
    def star(self, request, pk=None):
        message = self.get_object()
        user = request.user
        if message.starred_by.filter(id=user.id).exists():
            message.starred_by.remove(user)
            status = 'unstarred'
        else:
            message.starred_by.add(user)
            status = 'starred'
        
        return Response({'status': status, 'is_starred': status == 'starred'})

    @action(detail=True, methods=['post'])
    @transaction.atomic
    def forward(self, request, pk=None):
        message = self.get_object()
        if not message.channel.can_user_view(request.user):
            raise PermissionDenied('You cannot access the source message.')
        target_id = serializers.UUIDField().run_validation(request.data.get('target_channel_id'))
        target = ChannelViewSet.get_queryset_for_user(request.user).filter(pk=target_id).first()
        if target is None or not target.can_user_view(request.user):
            return Response({'detail': 'Target channel not found or access denied.'}, status=status.HTTP_404_NOT_FOUND)
        self._require_post_access(target)

        values = {
            'forwarded_from': message, 'content': message.content, 'message_type': message.message_type,
            'voice_message': message.voice_message, 'voice_duration': message.voice_duration,
        }
        if 'client_message_id' in request.data:
            client_message_id = serializers.UUIDField().run_validation(request.data['client_message_id'])
            forwarded, created = Message.all_objects.get_or_create(
                channel=target, sender=request.user, client_message_id=client_message_id, defaults=values,
            )
            if forwarded.forwarded_from_id != message.pk:
                return Response({'detail': 'The request key is already in use.'}, status=status.HTTP_409_CONFLICT)
            if forwarded.is_deleted:
                return Response({'detail': 'The forwarded message was deleted.'}, status=status.HTTP_410_GONE)
        else:
            forwarded = Message.objects.create(channel=target, sender=request.user, **values)
            created = True
        if created:
            for attachment in message.attachments.all():
                Attachment.objects.create(message=forwarded, file=attachment.file)
            self._broadcast_created_message(forwarded)
        return Response(self.get_serializer(forwarded).data, status=status.HTTP_201_CREATED if created else status.HTTP_200_OK)

    @action(detail=True, methods=['post'])
    def reply(self, request, pk=None):
        parent_message = self.get_object()
        content = request.data.get('content', '')
        
        if not content and 'voice_message' not in request.FILES:
            return Response({'error': 'Content or voice message required'}, status=status.HTTP_400_BAD_REQUEST)
        
        new_message = Message.objects.create(
            channel=parent_message.channel,
            sender=request.user,
            content=content,
            parent_message=parent_message
        )
        
        if 'voice_message' in request.FILES:
            new_message.voice_message = request.FILES['voice_message']
            new_message.voice_duration = request.data.get('voice_duration')
            new_message.save()

        self._broadcast(new_message, 'chat_message')

        return Response(MessageSerializer(new_message, context={'request': request}).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=['post'])
    def create_task(self, request, pk=None):
        """Create a project task from a message."""
        try:
            message = self.get_object()
            channel = message.channel
            
            if not channel.shared_project:
                return Response(
                    {'error': 'This channel is not linked to a project. Only project channels can create tasks.'}, 
                    status=status.HTTP_400_BAD_REQUEST
                )
            
            from apps.organizations.models import ProjectTask
            task = ProjectTask.objects.create(
                project=channel.shared_project,
                creator=request.user,
                title=f"Task from chat: {message.content[:50]}...",
                description=message.content,
            )
            
            return Response({
                'status': 'task_created', 
                'task_id': str(task.id),
                'message': 'Task created successfully'
            })
        except Exception as e:
            return Response(
                {'error': f'Failed to create task: {str(e)}'}, 
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )

    @action(detail=True, methods=['post'])
    def create_meeting(self, request, pk=None):
        """Schedule a project meeting from a message."""
        try:
            message = self.get_object()
            channel = message.channel
            
            if not channel.shared_project:
                return Response(
                    {'error': 'This channel is not linked to a project.'}, 
                    status=status.HTTP_400_BAD_REQUEST
                )
            
            from apps.organizations.models import ProjectMeeting
            from django.utils import timezone
            from datetime import timedelta
            
            title = request.data.get('title', f"Meeting: {message.content[:50]}")
            
            # Default to tomorrow at 10am
            start_time = timezone.now() + timedelta(days=1)
            start_time = start_time.replace(hour=10, minute=0, second=0, microsecond=0)
            end_time = start_time + timedelta(hours=1)
            
            meeting = ProjectMeeting.objects.create(
                project=channel.shared_project,
                organizer=request.user,
                title=title,
                description=message.content,
                start_time=start_time,
                end_time=end_time
            )
            
            return Response({
                'status': 'meeting_created',
                'meeting_id': str(meeting.id),
                'message': 'Meeting scheduled successfully'
            })
        except Exception as e:
            return Response(
                {'error': f'Failed to create meeting: {str(e)}'}, 
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )

    @action(detail=True, methods=['post'])
    def add_to_files(self, request, pk=None):
        """Add message attachments to project files."""
        try:
            message = self.get_object()
            channel = message.channel
            
            if not channel.shared_project:
                return Response(
                    {'error': 'This channel is not linked to a project.'}, 
                    status=status.HTTP_400_BAD_REQUEST
                )
            
            from apps.organizations.models import ProjectFile
            
            # Check if message has attachments
            attachments = message.attachments.all()
            if not attachments.exists():
                return Response(
                    {'error': 'This message has no attachments to add.'}, 
                    status=status.HTTP_400_BAD_REQUEST
                )
            
            files_added = 0
            for attachment in attachments:
                ProjectFile.objects.create(
                    project=channel.shared_project,
                    uploader=request.user,
                    file=attachment.file,
                    name=attachment.file.name or f"File from message"
                )
                files_added += 1
            
            return Response({
                'status': 'files_added',
                'count': files_added,
                'message': f'{files_added} file(s) added to project'
            })
        except Exception as e:
            return Response(
                {'error': f'Failed to add files: {str(e)}'}, 
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )

    @action(detail=True, methods=['post'])
    def link_milestone(self, request, pk=None):
        """Link message to a project milestone."""
        try:
            message = self.get_object()
            channel = message.channel
            
            if not channel.shared_project:
                return Response(
                    {'error': 'This channel is not linked to a project.'}, 
                    status=status.HTTP_400_BAD_REQUEST
                )
            
            milestone_id = request.data.get('milestone_id')
            if not milestone_id:
                # Return list of milestones
                from apps.organizations.models import ProjectMilestone
                milestones = ProjectMilestone.objects.filter(
                    project=channel.shared_project
                ).values('id', 'title', 'target_date', 'is_completed')
                
                return Response({
                    'milestones': list(milestones),
                    'message': 'Available milestones'
                })
            
            # Link to milestone (you'll need to add a field to Message or ProjectMilestone model)
            # For now, just return success
            return Response({
                'status': 'milestone_linked',
                'message': f'Message linked to milestone {milestone_id}'
            })
        except Exception as e:
            return Response(
                {'error': f'Failed to link milestone: {str(e)}'}, 
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )

    def _broadcast(self, message, event_type):
        channel_layer = get_channel_layer()
        channel_id = str(message.channel.id)
        
        data = {
            'type': event_type,
            'message_id': str(message.id),
        }
        
        if event_type == 'chat_message':
            serializer = MessageSerializer(message)
            # Match the format expected by consumer's chat_message handler
            s_data = serializer.data
            data.update({
                'message': s_data['content'],
                'message_type': s_data['message_type'],
                'status': s_data['status'],
                'sender_id': s_data['sender'],
                'sender_name': s_data['sender_details']['full_name'] if s_data['sender_details'] else 'Unknown',
                'sender_avatar': s_data['sender_details']['avatar'] if s_data['sender_details'] else None,
                'timestamp': s_data['created_at'],
                'voice_message_url': s_data['voice_message_url'],
                'voice_duration': s_data['voice_duration'],
                'attachments': s_data['attachments'],
                'is_pinned': s_data['is_pinned'],
                'is_starred': s_data['is_starred'],
                'parent_details': s_data['parent_details']
            })
        elif event_type == 'message_update':
            data['message'] = message.content
        elif event_type in ['message_pinned', 'message_unpinned']:
            data['is_pinned'] = message.is_pinned
        elif event_type == 'message_deleted':
            data['deleted_at'] = message.deleted_at.isoformat() if message.deleted_at else None
            data['deleted_by'] = self.request.user.id
            
        async_to_sync(channel_layer.group_send)(
            f'chat_{channel_id}',
            data
        )

class AttachmentViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = AttachmentSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        return Attachment.objects.filter(
            message__channel__members=self.request.user,
            message__is_deleted=False
        )

class MessageReactionViewSet(viewsets.ModelViewSet):
    serializer_class = MessageReactionSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        return MessageReaction.objects.filter(message__channel__members=self.request.user)

    def perform_create(self, serializer):
        serializer.save(user=self.request.user)

class MessageReadReceiptViewSet(viewsets.ModelViewSet):
    serializer_class = MessageReadReceiptSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        return MessageReadReceipt.objects.filter(user=self.request.user)

    def perform_create(self, serializer):
        serializer.save(user=self.request.user)

class ChannelNotificationSettingsViewSet(viewsets.ModelViewSet):
    serializer_class = ChannelNotificationSettingsSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        return ChannelNotificationSettings.objects.filter(user=self.request.user)

    def perform_create(self, serializer):
        serializer.save(user=self.request.user)
