import json
import os
import secrets

from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from django.db import transaction
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.utils import timezone
from rest_framework import viewsets, permissions, filters, serializers
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response

from apps.accounts.models import Notification
from .socket_ticket import issue_ticket
from apps.chat_channels.models import Call, CallParticipant, Channel
from .serializers import CallSerializer, CallParticipantSerializer

class CallViewSet(viewsets.ModelViewSet):
    queryset = Call.objects.all()
    serializer_class = CallSerializer
    permission_classes = [permissions.IsAuthenticated]
    http_method_names = ['get', 'post', 'head', 'options']
    filter_backends = [filters.OrderingFilter]
    ordering_fields = ['created_at']
    ordering = ['-created_at']

    def get_queryset(self):
        # Users see calls they initiated or are participants in
        return self.queryset.filter(
            participants=self.request.user
        ).distinct()

    @action(detail=False, methods=['post'])
    @transaction.atomic
    def start(self, request):
        channel_id = serializers.UUIDField().run_validation(request.data.get('channel'))
        kind = serializers.ChoiceField(['AUDIO', 'VIDEO']).run_validation(request.data.get('call_type'))
        if not request.user.organization_id:
            raise PermissionDenied('Join a workspace before starting a call.')
        channel = get_object_or_404(Channel.objects.select_for_update(), pk=channel_id, organization_id=request.user.organization_id)
        if not channel.can_user_view(request.user):
            raise PermissionDenied('You do not have access to this channel.')
        invited = [member for member in channel.members.filter(is_active=True).exclude(pk=request.user.pk)
                   if channel.can_user_view(member)]
        if not invited:
            raise ValidationError('There are no other members to call in this channel.')
        call = Call.objects.create(initiator=request.user, call_type=kind, channel=channel,
                                   room_id=secrets.token_urlsafe(16), status=Call.CallStatus.RINGING)
        CallParticipant.objects.bulk_create([
            CallParticipant(call=call, user=member, status=CallParticipant.ParticipantStatus.INVITED)
            for member in invited
        ] + [CallParticipant(call=call, user=request.user, status=CallParticipant.ParticipantStatus.JOINED,
                            joined_at=timezone.now())])
        for member in invited:
            notice = Notification.notify(
                recipient=member, sender=request.user, notification_type='CALL',
                title=f'Incoming {call.get_call_type_display()}',
                content=f'{request.user.get_full_name() or request.user.username} is calling you',
                link=reverse('calls:call_room', args=[call.pk]),
            )
            transaction.on_commit(lambda notice=notice: publish_invitation(notice, call), robust=True)
        return Response(self.get_serializer(call).data, status=201)

    def _locked_call(self):
        call = get_object_or_404(Call.objects.select_for_update(), pk=self.get_object().pk)
        if call.channel_id and not call.channel.can_user_view(self.request.user):
            raise PermissionDenied('You no longer have access to the call channel.')
        return call

    @action(detail=True, methods=['post'])
    @transaction.atomic
    def join(self, request, pk=None):
        call = self._locked_call()
        if call.status not in (Call.CallStatus.RINGING, Call.CallStatus.ACTIVE):
            raise ValidationError('This call is no longer available.')
        participant = get_object_or_404(call.participant_records, user=request.user)
        if participant.status != CallParticipant.ParticipantStatus.JOINED:
            participant.status = CallParticipant.ParticipantStatus.JOINED
            participant.joined_at = timezone.now()
            participant.left_at = None
            participant.save(update_fields=['status', 'joined_at', 'left_at'])
        if call.status == Call.CallStatus.RINGING and call.initiator_id != request.user.pk:
            call.status = Call.CallStatus.ACTIVE
            call.started_at = timezone.now()
            call.save(update_fields=['status', 'started_at'])
        try:
            ice = json.loads(os.environ.get('CONNECTFLOW_CALL_ICE_SERVERS', '[{"urls":"stun:stun.l.google.com:19302"}]'))
            if not isinstance(ice, list):
                raise ValueError
        except ValueError:
            raise ValidationError('Call media configuration is unavailable.')
        return Response({'protocol': issue_ticket(request.user, call), 'ice_servers': ice})

    @action(detail=True, methods=['post'])
    @transaction.atomic
    def leave(self, request, pk=None):
        return self._finish(request, 'leave')

    @action(detail=True, methods=['post'])
    @transaction.atomic
    def reject(self, request, pk=None):
        return self._finish(request, 'reject')

    @action(detail=True, methods=['post'])
    @transaction.atomic
    def end(self, request, pk=None):
        return self._finish(request, 'end')

    def _finish(self, request, operation):
        call = self._locked_call()
        if operation == 'end' and request.user.pk != call.initiator_id:
            raise PermissionDenied('Only the caller can end the call for everyone.')
        if call.status not in (Call.CallStatus.RINGING, Call.CallStatus.ACTIVE):
            return Response(self.get_serializer(call).data)
        participants = call.participant_records
        participant = get_object_or_404(participants, user=request.user)
        statuses = CallParticipant.ParticipantStatus
        now = timezone.now()
        ended = operation == 'end'
        if operation == 'reject':
            if participant.status not in (statuses.INVITED, statuses.RINGING):
                raise ValidationError('This invitation is no longer pending.')
            participants.filter(pk=participant.pk).update(status=statuses.REJECTED, left_at=now)
            ended = call.status == Call.CallStatus.RINGING and not participants.exclude(user_id=call.initiator_id).filter(
                status__in=[statuses.INVITED, statuses.RINGING, statuses.JOINED],
            ).exists()
        elif operation == 'leave':
            participants.filter(pk=participant.pk).update(status=statuses.LEFT, left_at=now)
            ended = not participants.filter(status=statuses.JOINED).exists()
        if ended:
            participants.filter(status__in=[statuses.INVITED, statuses.RINGING, statuses.JOINED]).update(
                status=statuses.LEFT, left_at=now,
            )
            call.status = Call.CallStatus.REJECTED if operation == 'reject' else Call.CallStatus.ENDED
            call.ended_at = now
            call.save(update_fields=['status', 'ended_at'])
            transaction.on_commit(lambda: broadcast_call_end(call, request.user), robust=True)
        return Response(self.get_serializer(call).data)


def publish_invitation(notice, call):
    layer = get_channel_layer()
    if layer:
        async_to_sync(layer.group_send)(f'notifications_{notice.recipient_id}', {
            'type': 'send_notification', 'id': str(notice.pk), 'title': notice.title,
            'content': notice.content, 'notification_type': 'CALL', 'link': notice.link,
            'call_id': str(call.pk), 'call_type': call.call_type,
        })


def broadcast_call_end(call, user):
    layer = get_channel_layer()
    if layer:
        async_to_sync(layer.group_send)(f'call_{call.pk}', {'type': 'call_ended', 'user_id': str(user.pk)})


class CallParticipantViewSet(viewsets.ModelViewSet):
    queryset = CallParticipant.objects.all()
    serializer_class = CallParticipantSerializer
    permission_classes = [permissions.IsAuthenticated]
    http_method_names = ['get', 'head', 'options']

    def get_queryset(self):
        # Participants can see their own status and others in the same calls
        return self.queryset.filter(
            call__participants=self.request.user
        ).distinct()
