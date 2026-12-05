from django.db import models
from django.utils.translation import gettext_lazy as _
from django.contrib.auth import get_user_model
import uuid
from cloudinary.models import CloudinaryField

User = get_user_model()


class Channel(models.Model):
    """
    Channel model - represents communication channels.
    Different types: Official, Department, Team, Project, Private, Direct
    """
    
    class ChannelType(models.TextChoices):
        OFFICIAL = 'OFFICIAL', _('Official Announcement')
        DEPARTMENT = 'DEPARTMENT', _('Department Channel')
        TEAM = 'TEAM', _('Team Channel')
        PROJECT = 'PROJECT', _('Project Channel')
        PRIVATE = 'PRIVATE', _('Private Group')
        DIRECT = 'DIRECT', _('Direct Message')
        BREAKOUT = 'BREAKOUT', _('Breakout Room')
    
    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False
    )
    
    name = models.CharField(
        max_length=200,
        help_text=_("Channel name")
    )
    
    description = models.TextField(
        blank=True,
        help_text=_("Channel description")
    )
    
    channel_type = models.CharField(
        max_length=20,
        choices=ChannelType.choices,
        default=ChannelType.TEAM,
        help_text=_("Type of channel")
    )
    
    organization = models.ForeignKey(
        'organizations.Organization',
        on_delete=models.CASCADE,
        related_name='channels',
        help_text=_("Organization this channel belongs to")
    )
    
    # Related entities (optional - depends on channel type)
    department = models.ForeignKey(
        'organizations.Department',
        on_delete=models.CASCADE,
        related_name='channels',
        null=True,
        blank=True,
        help_text=_("Department (for department channels)")
    )
    
    team = models.ForeignKey(
        'organizations.Team',
        on_delete=models.CASCADE,
        related_name='channels',
        null=True,
        blank=True,
        help_text=_("Team (for team channels)")
    )
    
    parent_channel = models.ForeignKey(
        'self',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='breakout_rooms',
        help_text=_("Parent channel for breakout rooms")
    )
    
    shared_project = models.ForeignKey(
        'organizations.SharedProject',
        on_delete=models.CASCADE,
        related_name='channels',
        null=True,
        blank=True,
        help_text=_("Shared project this channel belongs to")
    )
    
    # Channel ownership and membership
    created_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        related_name='created_channels',
        help_text=_("User who created this channel")
    )
    
    members = models.ManyToManyField(
        User,
        related_name='channels',
        blank=True,
        help_text=_("Channel members")
    )
    
    # Channel settings
    is_private = models.BooleanField(
        default=False,
        help_text=_("Is this a private channel?")
    )
    
    is_archived = models.BooleanField(
        default=False,
        help_text=_("Is this channel archived?")
    )
    
    is_active = models.BooleanField(
        default=True,
        help_text=_("Is this breakout room active?")
    )
    
    read_only = models.BooleanField(
        default=False,
        help_text=_("Is this channel read-only? (only admins can post)")
    )
    
    # Timestamps
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    
    class Meta:
        db_table = 'channels'
        verbose_name = _('Channel')
        verbose_name_plural = _('Channels')
        ordering = ['-created_at']
        unique_together = [['organization', 'name']]
    
    def __str__(self):
        return f"#{self.name} ({self.get_channel_type_display()})"
    
    @property
    def member_count(self):
        """Return number of members in this channel."""
        return self.members.count()
    
    def can_user_post(self, user):
        """Check if user can post in this channel."""
        if self.read_only:
            # Only super admins and channel creator can post in read-only channels
            return user.is_admin or self.created_by == user
        
        # In Shared Projects, all project members can usually post unless restricted
        if self.shared_project:
            return self.shared_project.members.filter(pk=user.pk).exists()
            
        return self.members.filter(pk=user.pk).exists()
    
    def can_user_view(self, user):
        """Check if user can view this channel."""
        # If it's a shared project channel, only project members can view
        if self.shared_project:
            return user in self.shared_project.members.all()

        # Super admins can view everything in their organization
        if user.is_admin and user.organization == self.organization:
            return True
        
        # Official channels - everyone in org can view
        if self.channel_type == self.ChannelType.OFFICIAL:
            return user.organization == self.organization
        
        # Department channels - department members can view
        if self.channel_type == self.ChannelType.DEPARTMENT and self.department:
            return self.department.teams.filter(members=user).exists()
        
        # Team channels - team members can view
        if self.channel_type == self.ChannelType.TEAM and self.team:
            return self.team.members.filter(pk=user.pk).exists()
        
        # Private/Project/Direct/Breakout - only members can view
        return self.members.filter(pk=user.pk).exists()


class MessageManager(models.Manager):
    def get_queryset(self):
        return super().get_queryset().filter(is_deleted=False)


class Message(models.Model):
    """
    Message model - represents messages in channels.
    Supports text, files, mentions, reactions, and threading.
    """
    
    class MessageType(models.TextChoices):
        TEXT = 'TEXT', _('Text')
        EMOJI = 'EMOJI', _('Emoji')
        VOICE = 'VOICE', _('Voice Note')
        IMAGE = 'IMAGE', _('Image')
        VIDEO = 'VIDEO', _('Video')
        FILE = 'FILE', _('File')
        SYSTEM = 'SYSTEM', _('System Notice')

    class MessageStatus(models.TextChoices):
        SENDING = 'SENDING', _('Sending')
        SENT = 'SENT', _('Sent')
        DELIVERED = 'DELIVERED', _('Delivered')
        READ = 'READ', _('Read')
        FAILED = 'FAILED', _('Failed')

    # Managers
    objects = MessageManager()
    all_objects = models.Manager() # Default manager to access everything
    
    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False
    )
    
    client_message_id = models.UUIDField(null=True, blank=True, editable=False)

    message_type = models.CharField(
        max_length=10,
        choices=MessageType.choices,
        default=MessageType.TEXT,
        db_index=True,
        null=True,
        blank=True
    )

    status = models.CharField(
        max_length=10,
        choices=MessageStatus.choices,
        default=MessageStatus.SENT,
        db_index=True,
        null=True,
        blank=True
    )
    
    # Rich text formatting
    formatted_content = models.TextField(
        null=True,
        blank=True,
        help_text=_("HTML-formatted content from markdown")
    )
    
    has_formatting = models.BooleanField(
        default=False,
        help_text=_("Whether message contains markdown formatting")
    )

    channel = models.ForeignKey(
        Channel,
        on_delete=models.CASCADE,
        related_name='messages',
        help_text=_("Channel this message belongs to")
    )
    
    sender = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name='sent_messages',
        help_text=_("User who sent this message")
    )
    
    content = models.TextField(
        blank=True,
        default='',
        help_text=_("Message content")
    )
    
    # Threading support
    parent_message = models.ForeignKey(
        'self',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='replies',
        help_text=_("Parent message if this is a reply")
    )
    
    # Voice message
    voice_message = CloudinaryField(
        'voice_message',
        folder='messages/voice',
        resource_type='auto',
        null=True,
        blank=True,
        help_text=_("Voice message audio file")
    )
    
    voice_duration = models.IntegerField(
        null=True,
        blank=True,
        help_text=_("Duration of voice message in seconds")
    )
    
    # Message status
    is_edited = models.BooleanField(
        default=False,
        help_text=_("Has this message been edited?")
    )
    
    last_edited_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text=_("When the message was last edited")
    )
    
    edited_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='edited_messages',
        help_text=_("User who last edited this message (usually the sender)")
    )

    is_pinned = models.BooleanField(
        default=False,
        help_text=_("Is this message pinned?")
    )

    starred_by = models.ManyToManyField(
        User,
        related_name='starred_messages',
        blank=True,
        help_text=_("Users who starred this message")
    )

    forwarded_from = models.ForeignKey(
        'self',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='forwards',
        help_text=_("Original message if this was forwarded")
    )
    
    is_deleted = models.BooleanField(
        default=False,
        help_text=_("Is this message deleted?")
    )

    deleted_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text=_("When the message was deleted")
    )

    deleted_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='deleted_messages',
        help_text=_("User who deleted this message")
    )
    
    # Timestamps
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    
    def save(self, *args, **kwargs):
        """Override save to process markdown formatting."""
        if self.content and self.message_type == 'TEXT':
            from .markdown_utils import convert_markdown_to_html, has_markdown_formatting
            
            # Check if content has markdown
            self.has_formatting = has_markdown_formatting(self.content)
            
            # Convert markdown to HTML if present
            if self.has_formatting:
                self.formatted_content = convert_markdown_to_html(self.content)
            else:
                self.formatted_content = None
        
        super().save(*args, **kwargs)
    
    class Meta:
        db_table = 'messages'
        verbose_name = _('Message')
        verbose_name_plural = _('Messages')
        ordering = ['-is_pinned', 'created_at']
        constraints = [
            models.UniqueConstraint(
                fields=['channel', 'sender', 'client_message_id'],
                name='unique_message_client_id_per_sender_channel',
            ),
        ]
        indexes = [
            models.Index(fields=['channel', 'created_at']),
            models.Index(fields=['sender', 'created_at']),
        ]
    
    def __str__(self):
        return f"{self.sender.username} in #{self.channel.name}: {self.content[:50]}"
    
    def delete(self, *args, **kwargs):
        """Standard Django delete - handles optional force parameter."""
        kwargs.pop('force', None) # Remove force if passed
        super().delete(*args, **kwargs)

    def soft_delete(self, user=None):
        """Perform a soft delete."""
        from django.utils import timezone
        self.is_deleted = True
        self.deleted_at = timezone.now()
        self.message_type = self.MessageType.SYSTEM
        self.content = 'This message was deleted.'
        if user:
            self.deleted_by = user
        self.save()
    
    @property
    def reply_count(self):
        """Return number of replies to this message."""
        return self.replies.count()
    
    @property
    def reaction_summary(self):
        """Return summary of reactions."""
        reactions = self.reactions.values('emoji').annotate(count=models.Count('id'))
        return {r['emoji']: r['count'] for r in reactions}
    
    @property
    def reaction_details(self):
        """Return detailed reactions with users who reacted."""
        from collections import defaultdict
        reactions_dict = defaultdict(list)
        for reaction in self.reactions.select_related('user').all():
            reactions_dict[reaction.emoji].append({
                'user_id': reaction.user.id,
                'username': reaction.user.get_full_name(),
                'avatar': reaction.user.avatar.url if reaction.user.avatar else None
            })
        return dict(reactions_dict)


class Attachment(models.Model):
    """
    Attachment model - represents files attached to messages.
    """
    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False
    )
    message = models.ForeignKey(
        Message,
        related_name='attachments',
        on_delete=models.CASCADE,
        help_text=_("Message this attachment belongs to")
    )
    file = CloudinaryField(
        'file',
        folder='messages/attachments',
        resource_type='auto',
        help_text=_("Attached file")
    )
    uploaded_at = models.DateTimeField(
        auto_now_add=True
    )
    
    class Meta:
        db_table = 'message_attachments'
        verbose_name = _('Message Attachment')
        verbose_name_plural = _('Message Attachments')
        ordering = ['uploaded_at']

    def __str__(self):
        return f"Attachment for Message ID: {self.message.id}"
        
    @property
    def is_image(self):
        """Check if file is an image."""
        try:
            if hasattr(self.file, 'resource_type'):
                return self.file.resource_type == 'image'
        except Exception:  # nosec
            pass
        
        extensions = ('.png', '.jpg', '.jpeg', '.gif', '.webp', '.bmp', '.svg')
        name = str(self.file).lower()
        if name.endswith(extensions):
            return True
        try:
            return self.file.url.lower().split('?')[0].endswith(extensions)
        except Exception:  # nosec
            return False
    
    @property
    def is_video(self):
        """Check if file is a video."""
        try:
            if hasattr(self.file, 'resource_type'):
                return self.file.resource_type == 'video'
        except Exception:  # nosec
            pass

        extensions = ('.mp4', '.mov', '.webm', '.avi', '.mkv')
        name = str(self.file).lower()
        if name.endswith(extensions):
            return True
        try:
            return self.file.url.lower().split('?')[0].endswith(extensions)
        except Exception:  # nosec
            return False



class MessageReaction(models.Model):
    """
    MessageReaction model - represents emoji reactions to messages.
    """
    
    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False
    )
    
    message = models.ForeignKey(
        Message,
        on_delete=models.CASCADE,
        related_name='reactions',
        help_text=_("Message being reacted to")
    )
    
    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name='message_reactions',
        help_text=_("User who reacted")
    )
    
    emoji = models.CharField(
        max_length=10,
        help_text=_("Emoji reaction (e.g., 👍, ❤️, 😊)")
    )
    
    created_at = models.DateTimeField(auto_now_add=True)
    
    class Meta:
        db_table = 'message_reactions'
        verbose_name = _('Message Reaction')
        verbose_name_plural = _('Message Reactions')
        unique_together = [['message', 'user', 'emoji']]
        ordering = ['created_at']
    
    def __str__(self):
        return f"{self.user.username} reacted {self.emoji} to message"


class MessageReadReceipt(models.Model):
    """
    MessageReadReceipt model - tracks when users read messages.
    """
    
    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False
    )
    
    message = models.ForeignKey(
        Message,
        on_delete=models.CASCADE,
        related_name='read_receipts',
        help_text=_("Message that was read")
    )
    
    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name='read_messages',
        help_text=_("User who read the message")
    )
    
    read_at = models.DateTimeField(auto_now_add=True)
    
    class Meta:
        db_table = 'message_read_receipts'
        verbose_name = _('Message Read Receipt')
        verbose_name_plural = _('Message Read Receipts')
        unique_together = [['message', 'user']]
        ordering = ['read_at']
    
    def __str__(self):
        return f"{self.user.username} read message at {self.read_at}"


# SIGNALS (Placed at the bottom to avoid NameErrors)
from django.db.models.signals import m2m_changed, post_delete
from django.dispatch import receiver
from django.urls import reverse
import cloudinary.uploader

@receiver(post_delete, sender=Message)
def delete_message_voice_from_cloudinary(sender, instance, **kwargs):
    if instance.voice_message:
        try:
            cloudinary.uploader.destroy(instance.voice_message.public_id)
        except Exception as e:
            try:
                cloudinary.uploader.destroy(instance.voice_message.name)
            except:
                print(f"Cloudinary deletion error: {e}")

@receiver(post_delete, sender=Attachment)
def delete_attachment_from_cloudinary(sender, instance, **kwargs):
    if instance.file:
        try:
            cloudinary.uploader.destroy(instance.file.public_id)
        except Exception as e:
            print(f"Cloudinary deletion error: {e}")

@receiver(m2m_changed, sender=Channel.members.through)
def notify_members_added_to_channel(sender, instance, action, pk_set, **kwargs):
    if action == "post_add":
        from apps.accounts.models import Notification, User
        from asgiref.sync import async_to_sync
        from channels.layers import get_channel_layer
        
        channel_layer = get_channel_layer()
        
        for user_id in pk_set:
            try:
                user = User.objects.get(pk=user_id)
                if user == instance.created_by:
                    continue
                
                link = reverse('chat_channels:channel_detail', kwargs={'pk': instance.pk})
                notification = Notification.notify(
                    recipient=user,
                    sender=instance.created_by,
                    title=f"New Channel: #{instance.name}",
                    content=f"You have been added to the channel #{instance.name}.",
                    notification_type='CHANNEL',
                    link=link
                )
                
                # Broadcast via WebSocket
                async_to_sync(channel_layer.group_send)(
                    f"notifications_{user.id}",
                    {
                        'type': 'send_notification',
                        'id': str(notification.id),
                        'title': notification.title,
                        'content': notification.content,
                        'notification_type': notification.notification_type,
                        'link': notification.link,
                    }
                )
            except Exception as e:
                print(f"Error sending notification: {e}")

class ChannelNotificationSettings(models.Model):
    """User-specific notification settings for a channel."""
    
    class NotificationLevel(models.TextChoices):
        ALL = 'ALL', _('All messages')
        MENTIONS = 'MENTIONS', _('Mentions only')
        DMS = 'DMS', _('Direct messages only')
        NOTHING = 'NOTHING', _('Nothing')
    
    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name='channel_notification_settings'
    )
    
    channel = models.ForeignKey(
        Channel,
        on_delete=models.CASCADE,
        related_name='notification_settings'
    )
    
    notification_level = models.CharField(
        max_length=20,
        choices=NotificationLevel.choices,
        default=NotificationLevel.ALL
    )
    
    is_muted = models.BooleanField(default=False)
    muted_until = models.DateTimeField(null=True, blank=True)
    
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    
    class Meta:
        unique_together = ['user', 'channel']
        verbose_name = _("Channel Notification Setting")
        verbose_name_plural = _("Channel Notification Settings")
    
    def __str__(self):
        return f"{self.user.username} - {self.channel.name}: {self.notification_level}"
    
    @property
    def is_currently_muted(self):
        """Check if channel is currently muted."""
        from django.utils import timezone
        if not self.is_muted:
            return False
        if self.muted_until and self.muted_until < timezone.now():
            # Auto-unmute if time expired
            self.is_muted = False
            self.muted_until = None
            self.save()
            return False
        return True



class Call(models.Model):
    """Voice/Video call model."""
    
    class CallType(models.TextChoices):
        AUDIO = 'AUDIO', _('Audio Call')
        VIDEO = 'VIDEO', _('Video Call')
        SCREEN = 'SCREEN', _('Screen Share')
    
    class CallStatus(models.TextChoices):
        INITIATING = 'INITIATING', _('Initiating')
        RINGING = 'RINGING', _('Ringing')
        ACTIVE = 'ACTIVE', _('Active')
        ENDED = 'ENDED', _('Ended')
        MISSED = 'MISSED', _('Missed')
        REJECTED = 'REJECTED', _('Rejected')
        FAILED = 'FAILED', _('Failed')
    
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    
    # Call metadata
    call_type = models.CharField(
        max_length=10,
        choices=CallType.choices,
        default=CallType.AUDIO
    )
    
    status = models.CharField(
        max_length=15,
        choices=CallStatus.choices,
        default=CallStatus.INITIATING
    )
    
    # Participants
    initiator = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name='initiated_calls'
    )
    
    channel = models.ForeignKey(
        Channel,
        on_delete=models.CASCADE,
        related_name='calls',
        null=True,
        blank=True,
        help_text=_("Channel for group calls")
    )
    
    participants = models.ManyToManyField(
        User,
        related_name='calls',
        through='CallParticipant'
    )
    
    # Call timing
    started_at = models.DateTimeField(null=True, blank=True)
    ended_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    
    # WebRTC session data
    room_id = models.CharField(max_length=100, unique=True)
    
    # Call settings
    is_recording = models.BooleanField(default=False)
    recording_url = models.URLField(blank=True, null=True)
    
    class Meta:
        ordering = ['-created_at']
        verbose_name = _("Call")
        verbose_name_plural = _("Calls")
    
    def __str__(self):
        return f"{self.get_call_type_display()} - {self.initiator.username} - {self.status}"
    
    @property
    def duration(self):
        """Calculate call duration."""
        if self.started_at and self.ended_at:
            return (self.ended_at - self.started_at).total_seconds()
        return 0
    
    @property
    def is_active(self):
        """Check if call is currently active."""
        return self.status in [self.CallStatus.RINGING, self.CallStatus.ACTIVE]


class CallParticipant(models.Model):
    """Track individual participants in a call."""
    
    class ParticipantStatus(models.TextChoices):
        INVITED = 'INVITED', _('Invited')
        RINGING = 'RINGING', _('Ringing')
        JOINED = 'JOINED', _('Joined')
        LEFT = 'LEFT', _('Left')
        REJECTED = 'REJECTED', _('Rejected')
        MISSED = 'MISSED', _('Missed')
    
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    
    call = models.ForeignKey(Call, on_delete=models.CASCADE, related_name='participant_records')
    user = models.ForeignKey(User, on_delete=models.CASCADE)
    
    status = models.CharField(
        max_length=10,
        choices=ParticipantStatus.choices,
        default=ParticipantStatus.INVITED
    )
    
    # Media state
    is_audio_enabled = models.BooleanField(default=True)
    is_video_enabled = models.BooleanField(default=True)
    is_screen_sharing = models.BooleanField(default=False)
    
    # Timing
    joined_at = models.DateTimeField(null=True, blank=True)
    left_at = models.DateTimeField(null=True, blank=True)
    
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    
    class Meta:
        unique_together = ['call', 'user']
        verbose_name = _("Call Participant")
        verbose_name_plural = _("Call Participants")
    
    def __str__(self):
        return f"{self.user.username} in {self.call.room_id} - {self.status}"


class ChatPushDevice(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE)
    token = models.CharField(max_length=150, unique=True)
    updated_at = models.DateTimeField(auto_now=True)


class ChatPushDelivery(models.Model):
    message = models.ForeignKey(Message, on_delete=models.CASCADE)
    device = models.ForeignKey(ChatPushDevice, on_delete=models.CASCADE)
    recipient = models.ForeignKey(User, on_delete=models.CASCADE)
    available_at = models.DateTimeField(db_index=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    ticket_id = models.CharField(max_length=100, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['message', 'device'], name='unique_chat_push_message_device'),
        ]
