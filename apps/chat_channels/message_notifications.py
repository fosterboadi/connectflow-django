import re

from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from django.urls import reverse

from apps.accounts.models import Notification, User

from .models import Channel, ChannelNotificationSettings


def notify_for_message(message):
    channel = message.channel
    sender = message.sender
    mentioned = User.objects.filter(username__in=set(re.findall(r'@(\w+)', message.content)))
    recipients = {user.pk: (user, 'MENTION') for user in mentioned}
    if message.parent_message_id:
        parent_sender = message.parent_message.sender
        recipients.setdefault(parent_sender.pk, (parent_sender, 'REPLY'))
    if channel.channel_type == Channel.ChannelType.DIRECT:
        for member in channel.members.all():
            recipients.setdefault(member.pk, (member, 'DIRECT'))

    preferences = {
        item.user_id: item for item in ChannelNotificationSettings.objects.filter(
            channel=channel, user_id__in=recipients,
        )
    }
    titles = {
        'MENTION': f'Mentioned in #{channel.name}',
        'REPLY': f'New reply in #{channel.name}',
        'DIRECT': f'New message from {sender.get_full_name() or sender.username}',
    }
    link = reverse('chat_channels:channel_detail', kwargs={'pk': channel.pk})
    layer = get_channel_layer()
    for user, reason in recipients.values():
        if user.pk == sender.pk or not user.is_active or not channel.can_user_view(user):
            continue
        preference = preferences.get(user.pk)
        if preference:
            level = preference.notification_level
            if preference.is_currently_muted or level == ChannelNotificationSettings.NotificationLevel.NOTHING:
                continue
            if level == ChannelNotificationSettings.NotificationLevel.MENTIONS and reason != 'MENTION':
                continue
            if level == ChannelNotificationSettings.NotificationLevel.DMS and channel.channel_type != Channel.ChannelType.DIRECT:
                continue
        notification = Notification.notify(
            recipient=user, sender=sender, title=titles[reason], content=message.content[:100],
            notification_type='MENTION' if reason == 'MENTION' else 'MESSAGE', link=link,
        )
        if layer:
            async_to_sync(layer.group_send)(f'notifications_{user.pk}', {
                'type': 'send_notification', 'id': str(notification.pk), 'title': notification.title,
                'content': notification.content, 'notification_type': notification.notification_type,
                'link': notification.link, 'created_at': 'Just now',
            })
