import logging
import re
from datetime import timedelta

import requests
from django.conf import settings
from django.db.models import F
from django.db.models.signals import post_save
from django.dispatch import receiver
from django.utils import timezone

from .models import ChannelNotificationSettings, ChatPushDelivery, ChatPushDevice, Message

logger = logging.getLogger(__name__)
EXPO_PUSH_ORIGIN = 'https://exp.host/--/api/v2/push'
MAX_ATTEMPTS = 5


@receiver(post_save, sender=Message, dispatch_uid='queue_chat_push')
def queue_chat_push(sender, instance, created, raw, **kwargs):
    if raw or not created or not settings.CONNECTFLOW_CHAT_PUSH_ENABLED:
        return
    channel = instance.channel
    if channel.is_archived or instance.is_deleted:
        return
    if channel.shared_project_id:
        devices = ChatPushDevice.objects.filter(user__in=channel.shared_project.members.all())
    elif channel.channel_type == channel.ChannelType.OFFICIAL:
        devices = ChatPushDevice.objects.filter(user__organization_id=channel.organization_id)
    elif channel.channel_type == channel.ChannelType.DEPARTMENT and channel.department_id:
        devices = ChatPushDevice.objects.filter(user__in=channel.department.teams.values('members'))
    elif channel.channel_type == channel.ChannelType.TEAM and channel.team_id:
        devices = ChatPushDevice.objects.filter(user__in=channel.team.members.all())
    else:
        devices = ChatPushDevice.objects.filter(user__in=channel.members.all())
    devices = devices.filter(user__is_active=True).exclude(user_id=instance.sender_id)
    ChatPushDelivery.objects.bulk_create([
        ChatPushDelivery(message=instance, device=device, recipient_id=device.user_id, available_at=timezone.now())
        for device in devices
    ], ignore_conflicts=True)


def can_deliver(delivery):
    message = delivery.message
    channel = message.channel
    recipient = delivery.recipient
    if (delivery.device.user_id != recipient.pk or not recipient.is_active
            or channel.is_archived or message.is_deleted or not channel.can_user_view(recipient)):
        return False
    preferences = ChannelNotificationSettings.objects.filter(channel=channel, user=recipient).first()
    if not preferences:
        return True
    if preferences.is_currently_muted:
        return False
    level = ChannelNotificationSettings.NotificationLevel
    if preferences.notification_level == level.MENTIONS:
        return recipient.username in re.findall(r'@(\w+)', message.content or '')
    return preferences.notification_level == level.ALL or (
        preferences.notification_level == level.DMS and channel.channel_type == channel.ChannelType.DIRECT
    )


def submit(path, payload):
    headers = {'Accept': 'application/json'}
    if settings.EXPO_PUSH_ACCESS_TOKEN:
        headers['Authorization'] = f'Bearer {settings.EXPO_PUSH_ACCESS_TOKEN}'
    response = requests.post(f'{EXPO_PUSH_ORIGIN}/{path}', json=payload, headers=headers, timeout=10)
    response.raise_for_status()
    return response.json()['data']


def process_delivery(delivery):
    if not can_deliver(delivery):
        delivery.delete()
        return
    if delivery.ticket_id:
        result = submit('getReceipts', {'ids': [delivery.ticket_id]}).get(delivery.ticket_id)
        if result is None:
            postpone(delivery)
            return
    else:
        result = submit('send', [{
            'to': delivery.device.token,
            'title': 'ConnectFlow',
            'body': 'You have a new chat message.',
            'sound': 'default',
            'channelId': 'chat',
            'ttl': 3600,
            'data': {'channelId': str(delivery.message.channel_id), 'recipientId': str(delivery.recipient_id)},
        }])[0]
        if result['status'] == 'ok':
            delivery.ticket_id = result['id']
            delivery.attempts = 0
            delivery.available_at = timezone.now() + timedelta(minutes=15)
            delivery.save(update_fields=['ticket_id', 'attempts', 'available_at'])
            return

    error = result.get('details', {}).get('error')
    if not delivery.ticket_id and error == 'MessageRateExceeded':
        postpone(delivery)
    elif error == 'DeviceNotRegistered':
        ChatPushDevice.objects.filter(pk=delivery.device_id, user_id=delivery.recipient_id).delete()
    else:
        if result.get('status') != 'ok':
            logger.warning('Expo declined chat push delivery %s', delivery.pk)
        delivery.delete()


def postpone(delivery):
    if delivery.attempts >= MAX_ATTEMPTS:
        logger.warning('Chat push delivery %s exhausted retries', delivery.pk)
        delivery.delete()
    else:
        delivery.available_at = timezone.now() + timedelta(minutes=2 ** delivery.attempts)
        delivery.save(update_fields=['available_at'])


def drain_push_queue(limit):
    now = timezone.now()
    candidates = ChatPushDelivery.objects.filter(available_at__lte=now).order_by('available_at', 'pk')
    for pk in list(candidates.values_list('pk', flat=True)[:limit]):
        claimed = ChatPushDelivery.objects.filter(pk=pk, available_at__lte=now).update(
            available_at=timezone.now() + timedelta(minutes=2), attempts=F('attempts') + 1,
        )
        if not claimed:
            continue
        delivery = ChatPushDelivery.objects.select_related('message__channel', 'device', 'recipient').filter(pk=pk).first()
        if not delivery:
            continue
        try:
            process_delivery(delivery)
        except (requests.RequestException, KeyError, IndexError, TypeError, ValueError):
            logger.warning('Unable to process chat push delivery %s', pk)
            postpone(delivery)
