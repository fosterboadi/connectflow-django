import logging
import os

import requests

from .models import Notification, PushDevice

logger = logging.getLogger(__name__)
EXPO_PUSH_URL = 'https://exp.host/--/api/v2/push/send'


def deliver_activity_push(notification_id):
    notice = Notification.objects.filter(pk=notification_id, recipient__is_active=True, is_read=False).first()
    if notice is None:
        return
    devices = list(PushDevice.objects.filter(user_id=notice.recipient_id).order_by('-updated_at')[:100])
    if not devices:
        return

    # Keep lock-screen previews generic, including if sign-out occurs while offline.
    payload = [{
        'to': device.token, 'title': 'ConnectFlow', 'body': 'You have new activity.',
        'data': {'kind': 'connectflow-activity', 'notificationId': str(notice.pk)},
        **({'channelId': 'activity'} if device.platform == 'android' else {}),
    } for device in devices]
    access_token = os.getenv('EXPO_PUSH_ACCESS_TOKEN')
    headers = {'Authorization': f'Bearer {access_token}'} if access_token else {}
    try:
        response = requests.post(EXPO_PUSH_URL, json=payload, headers=headers, timeout=4)
        response.raise_for_status()
        tickets = response.json().get('data', [])
    except (requests.RequestException, ValueError, AttributeError):
        logger.warning('Expo rejected or could not accept a ConnectFlow activity push.')
        return
    if not isinstance(tickets, list):
        return
    for device, ticket in zip(devices, tickets):
        details = ticket.get('details') if isinstance(ticket, dict) else None
        if isinstance(details, dict) and details.get('error') == 'DeviceNotRegistered':
            PushDevice.objects.filter(pk=device.pk, user_id=device.user_id, updated_at=device.updated_at).delete()
