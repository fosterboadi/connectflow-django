from rest_framework import serializers
from .models import Channel, Message, Attachment, MessageReaction, MessageReadReceipt, ChannelNotificationSettings
from apps.accounts.serializers import UserSerializer

class MessageReadReceiptSerializer(serializers.ModelSerializer):
    username = serializers.ReadOnlyField(source='user.username')
    
    class Meta:
        model = MessageReadReceipt
        fields = ['id', 'message', 'user', 'username', 'read_at']
        read_only_fields = ['user', 'read_at']

    def validate_message(self, message):
        request = self.context.get('request')
        if request and not message.channel.members.filter(pk=request.user.pk).exists():
            raise serializers.ValidationError(
                'You do not have access to this message.'
            )
        return message

class ChannelNotificationSettingsSerializer(serializers.ModelSerializer):
    class Meta:
        model = ChannelNotificationSettings
        fields = ['id', 'channel', 'notification_level', 'is_muted', 'muted_until']
        read_only_fields = ['user']

    def validate_channel(self, channel):
        request = self.context.get('request')
        if request and not channel.members.filter(pk=request.user.pk).exists():
            raise serializers.ValidationError(
                'You do not have access to this channel.'
            )
        return channel

class AttachmentSerializer(serializers.ModelSerializer):
    name = serializers.SerializerMethodField()
    url = serializers.SerializerMethodField()
    
    class Meta:
        model = Attachment
        fields = ['id', 'name', 'url', 'is_image', 'is_video']

    def get_name(self, obj):
        return obj.file.public_id.rsplit('/', 1)[-1]

    def get_url(self, obj):
        return obj.file.build_url(secure=True)

class MessageReactionSerializer(serializers.ModelSerializer):
    username = serializers.ReadOnlyField(source='user.username')
    
    class Meta:
        model = MessageReaction
        fields = ['id', 'message', 'emoji', 'user', 'username', 'created_at']
        read_only_fields = ['user']

    def validate_message(self, message):
        request = self.context.get('request')
        if request and not message.channel.members.filter(pk=request.user.pk).exists():
            raise serializers.ValidationError(
                'You do not have access to this message.'
            )
        return message

class MessageSerializer(serializers.ModelSerializer):
    voice_message_url = serializers.SerializerMethodField()
    sender_details = UserSerializer(source='sender', read_only=True)
    attachments = AttachmentSerializer(many=True, read_only=True)
    reactions = MessageReactionSerializer(many=True, read_only=True)
    star_count = serializers.SerializerMethodField()
    is_starred = serializers.SerializerMethodField()
    parent_details = serializers.SerializerMethodField()
    
    class Meta:
        model = Message
        fields = [
            'id', 'channel', 'sender', 'sender_details', 'content', 
            'message_type', 'status',
            'parent_message', 'parent_details', 'voice_message', 'voice_message_url', 'voice_duration',
            'is_edited', 'is_pinned', 'forwarded_from', 'star_count', 'is_starred',
            'is_deleted', 'deleted_at', 'deleted_by',
            'created_at', 'attachments', 'reactions'
        ]
        read_only_fields = ['sender', 'is_edited', 'is_deleted', 'created_at', 'is_pinned']

    def get_voice_message_url(self, obj):
        return obj.voice_message.build_url(secure=True) if obj.voice_message else None

    def validate_channel(self, channel):
        request = self.context.get('request')
        if request and not channel.members.filter(pk=request.user.pk).exists():
            raise serializers.ValidationError(
                'You do not have access to this channel.'
            )
        return channel

    def validate(self, attrs):
        channel = attrs.get('channel', getattr(self.instance, 'channel', None))
        parent = attrs.get('parent_message', getattr(self.instance, 'parent_message', None))
        if parent and channel and parent.channel_id != channel.pk:
            raise serializers.ValidationError({'parent_message': 'Replies must stay in the same channel.'})
        return attrs

    def get_parent_details(self, obj):
        if obj.parent_message:
            return {
                'id': str(obj.parent_message.id),
                'sender_name': obj.parent_message.sender.get_full_name() or obj.parent_message.sender.username,
                'content': obj.parent_message.content[:100] if not obj.parent_message.is_deleted else 'This message was deleted.'
            }
        return None

    def get_star_count(self, obj):
        return obj.starred_by.count()

    def get_is_starred(self, obj):
        request = self.context.get('request')
        if request and request.user.is_authenticated:
            return obj.starred_by.filter(id=request.user.id).exists()
        return False

class ChannelSerializer(serializers.ModelSerializer):
    member_count = serializers.SerializerMethodField()
    display_name = serializers.SerializerMethodField(required=False)
    project_name = serializers.CharField(source='shared_project.name', read_only=True, default=None)
    last_message = serializers.JSONField(read_only=True, default=None)
    unread_count = serializers.IntegerField(read_only=True, default=0)
    
    class Meta:
        model = Channel
        fields = [
            'id', 'name', 'description', 'channel_type', 'organization', 
            'is_private', 'read_only', 'member_count', 'created_at', 'display_name',
            'project_name', 'last_message', 'unread_count'
        ]
        read_only_fields = ['organization']

    def validate(self, attrs):
        request = self.context.get('request')
        organization = getattr(request.user, 'organization', None) if request else None
        if organization is not None:
            attrs['organization'] = organization
        return attrs

    def get_member_count(self, obj):
        # Prefer annotated value if available (more efficient)
        if hasattr(obj, 'member_count_annotated'):
            return obj.member_count_annotated
        # Fallback to model property
        return obj.member_count
    
    def get_display_name(self, obj):
        """Get a friendly display name for the channel"""
        try:
            request = self.context.get('request')
            
            # For DM channels, show the other participant's name
            if obj.channel_type == Channel.ChannelType.DIRECT and request and request.user:
                # Get the other member (not the current user)
                other_member = obj.members.exclude(id=request.user.id).first()
                if other_member:
                    full_name = other_member.get_full_name()
                    return full_name if full_name else other_member.username
                return "Direct Message"
            
            # For other channels, use the name or description
            return obj.name
        except Exception as e:
            # Fallback to basic name if anything fails
            return obj.name
