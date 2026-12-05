from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from apps.organizations.models import Organization

from .models import Channel, ChannelNotificationSettings, ChatPushDelivery, ChatPushDevice, Message
from .push import drain_push_queue


@override_settings(CONNECTFLOW_CHAT_PUSH_ENABLED=True)
class ChatPushTests(TestCase):
    def setUp(self):
        organization = Organization.objects.create(name='Push test', code='push-test')
        users = get_user_model().objects
        self.sender = users.create_user(username='sender', email='sender@example.com', organization=organization)
        self.recipient = users.create_user(username='recipient', email='recipient@example.com', organization=organization)
        self.channel = Channel.objects.create(
            name='Private', organization=organization, created_by=self.sender,
            channel_type=Channel.ChannelType.PRIVATE,
        )
        self.channel.members.add(self.sender, self.recipient)
        self.token = 'ExpoPushToken[recipient-token]'
        self.api = APIClient()
        self.api.force_authenticate(self.recipient)

    def register_device(self):
        result = self.api.post('/api/v1/push-devices/register/', {'token': self.token})
        self.assertEqual(result.status_code, 204)

    @patch('apps.chat_channels.push.submit')
    def test_queues_recipient_and_cleans_up_unregistered_device(self, submit):
        self.register_device()
        ChatPushDevice.objects.create(user=self.sender, token='ExpoPushToken[sender-token]')
        message = Message.objects.create(channel=self.channel, sender=self.sender, content='Private content')
        message.save()
        delivery = ChatPushDelivery.objects.get()
        self.assertEqual(delivery.recipient, self.recipient)
        submit.return_value = [{'status': 'ok', 'id': 'ticket'}]
        drain_push_queue(100)
        payload = submit.call_args.args[1][0]
        self.assertEqual(payload['to'], self.token)
        self.assertNotIn(message.content, payload['body'])
        self.assertEqual(ChatPushDelivery.objects.get().ticket_id, 'ticket')
        ChatPushDelivery.objects.update(available_at=timezone.now())
        submit.return_value = {'ticket': {'status': 'error', 'details': {'error': 'DeviceNotRegistered'}}}
        drain_push_queue(100)
        self.assertFalse(ChatPushDevice.objects.filter(token=self.token).exists())

    @patch('apps.chat_channels.push.submit')
    def test_honors_mute_added_after_queueing(self, submit):
        self.register_device()
        Message.objects.create(channel=self.channel, sender=self.sender, content='Hello')
        ChannelNotificationSettings.objects.create(channel=self.channel, user=self.recipient, is_muted=True)
        drain_push_queue(100)
        submit.assert_not_called()
        self.assertFalse(ChatPushDelivery.objects.exists())

    def test_only_owner_can_unregister_device(self):
        self.register_device()
        self.api.force_authenticate(self.sender)
        path = '/api/v1/push-devices/unregister/'
        self.assertEqual(self.api.post(path, {'token': self.token}).status_code, 204)
        self.assertTrue(ChatPushDevice.objects.filter(token=self.token).exists())
        self.api.force_authenticate(self.recipient)
        self.assertEqual(self.api.post(path, {'token': self.token}).status_code, 204)
        self.assertFalse(ChatPushDevice.objects.filter(token=self.token).exists())
