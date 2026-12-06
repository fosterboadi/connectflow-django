from django.test import override_settings
from django.urls import reverse
from rest_framework.test import APITestCase

from apps.accounts.models import Notification, User
from apps.organizations.models import Organization
from .models import Channel, Message


@override_settings(SECURE_SSL_REDIRECT=False)
class MobileChatControlTests(APITestCase):
    def setUp(self):
        organization = Organization.objects.create(name='Chat workspace', code='CHAT')
        partner = Organization.objects.create(name='Different workspace', code='OTHER')
        self.sender = User.objects.create_user(username='sender', organization=organization)
        self.recipient = User.objects.create_user(username='recipient', organization=organization)
        self.outsider = User.objects.create_user(username='outsider', organization=partner)
        self.client.force_authenticate(self.sender)

    def test_direct_conversation_is_shared_and_reused(self):
        url = reverse('channel-direct')
        first = self.client.post(url, {'recipient_id': self.recipient.pk})
        self.assertEqual(first.status_code, 200, first.data)
        self.client.force_authenticate(self.recipient)
        second = self.client.post(url, {'recipient_id': self.sender.pk})
        self.assertEqual(first.data['id'], second.data['id'])
        self.assertEqual(Channel.objects.get(pk=first.data['id']).members.count(), 2)

    def test_rejects_self_and_outside_recipient(self):
        url = reverse('channel-direct')
        self.assertEqual(self.client.post(url, {'recipient_id': self.sender.pk}).status_code, 400)
        self.assertEqual(self.client.post(url, {'recipient_id': self.outsider.pk}).status_code, 400)

    def test_preferences_are_private_to_the_channel_member(self):
        channel = Channel.objects.create(name='Private chat', organization=self.sender.organization, is_private=True)
        channel.members.add(self.sender, self.recipient)
        url = reverse('channel-preferences', args=[channel.pk])
        self.assertEqual(self.client.get(url).data, {'notification_level': 'ALL', 'is_muted': False})
        updated = self.client.patch(url, {'notification_level': 'MENTIONS', 'is_muted': True})
        self.assertEqual(updated.data, {'notification_level': 'MENTIONS', 'is_muted': True})
        self.assertEqual(self.client.get(url).data, updated.data)
        self.client.force_authenticate(self.recipient)
        self.assertEqual(self.client.get(url).data, {'notification_level': 'ALL', 'is_muted': False})
        self.client.force_authenticate(self.outsider)
        self.assertEqual(self.client.patch(url, {'is_muted': True}).status_code, 404)

    def test_rest_messages_honor_mute_and_do_not_alert_an_outsider(self):
        response = self.client.post(reverse('channel-direct'), {'recipient_id': self.recipient.pk})
        channel_id = response.data['id']
        preference_url = reverse('channel-preferences', args=[channel_id])
        self.client.force_authenticate(self.recipient)
        self.client.patch(preference_url, {'is_muted': True})
        self.client.force_authenticate(self.sender)
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(reverse('message-list'), {
                'channel': channel_id, 'content': 'Message for @outsider', 'message_type': 'TEXT',
            })
        self.assertEqual(response.status_code, 201)
        self.assertFalse(Notification.objects.filter(recipient=self.recipient, notification_type='MESSAGE').exists())
        self.assertFalse(Notification.objects.filter(recipient=self.outsider).exists())

        self.client.force_authenticate(self.recipient)
        self.client.patch(preference_url, {'is_muted': False})
        self.client.force_authenticate(self.sender)
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(reverse('message-list'), {
                'channel': channel_id, 'content': 'Another message', 'message_type': 'TEXT',
            })
        self.assertEqual(response.status_code, 201)
        self.assertEqual(Notification.objects.filter(recipient=self.recipient, notification_type='MESSAGE').count(), 1)

    def test_only_author_can_edit_text_and_deletion_is_soft(self):
        response = self.client.post(reverse('channel-direct'), {'recipient_id': self.recipient.pk})
        message = Message.objects.create(
            channel_id=response.data['id'], sender=self.sender, content='Original',
        )
        url = reverse('message-detail', args=[message.pk])
        self.client.force_authenticate(self.recipient)
        self.assertEqual(self.client.patch(url, {'content': 'Unauthorized'}).status_code, 403)
        self.assertEqual(self.client.delete(url).status_code, 403)
        self.client.force_authenticate(self.sender)
        self.assertEqual(self.client.patch(url, {'content': ' '}).status_code, 400)
        with self.captureOnCommitCallbacks(execute=True):
            updated = self.client.patch(url, {'content': 'Updated'})
        self.assertEqual(updated.status_code, 200, updated.data)
        self.assertTrue(updated.data['is_edited'])
        message.refresh_from_db()
        self.assertEqual(message.content, 'Updated')
        self.assertEqual(message.edited_by_id, self.sender.pk)
        with self.captureOnCommitCallbacks(execute=True):
            deleted = self.client.delete(url)
        self.assertEqual(deleted.status_code, 204)
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertTrue(Message.all_objects.get(pk=message.pk).is_deleted)

    def test_reactions_are_idempotent_and_limited_to_visible_messages(self):
        response = self.client.post(reverse('channel-direct'), {'recipient_id': self.recipient.pk})
        message = Message.objects.create(
            channel_id=response.data['id'], sender=self.sender, content='Hello',
        )
        url = reverse('message-reaction', args=[message.pk])
        self.client.force_authenticate(self.outsider)
        self.assertEqual(self.client.put(url, {'emoji': '👍', 'active': True}).status_code, 404)
        self.client.force_authenticate(self.recipient)
        self.assertEqual(self.client.put(url, {'emoji': 'invalid', 'active': True}).status_code, 400)
        for _ in range(2):
            response = self.client.put(url, {'emoji': '👍', 'active': True})
            self.assertEqual(response.status_code, 200, response.data)
            self.assertEqual([record['user'] for record in response.data['reactions']], [self.recipient.pk])
        for _ in range(2):
            response = self.client.put(url, {'emoji': '👍', 'active': False})
            self.assertEqual(response.data['reactions'], [])

    def test_pin_desired_state_can_be_retried(self):
        response = self.client.post(reverse('channel-direct'), {'recipient_id': self.recipient.pk})
        message = Message.objects.create(
            channel_id=response.data['id'], sender=self.sender, content='Keep this',
        )
        url = reverse('message-pin', args=[message.pk])
        self.client.force_authenticate(self.outsider)
        self.assertEqual(self.client.put(url, {'is_pinned': True}).status_code, 404)
        self.client.force_authenticate(self.recipient)
        for expected in (True, True, False, False):
            response = self.client.put(url, {'is_pinned': expected})
            self.assertEqual(response.status_code, 200, response.data)
            self.assertEqual(response.data['is_pinned'], expected)

    def test_forward_retry_preserves_source_and_checks_target(self):
        from uuid import uuid4

        source = Channel.objects.create(name='Source', organization=self.sender.organization)
        target = Channel.objects.create(name='Target', organization=self.sender.organization)
        source.members.add(self.sender)
        target.members.add(self.sender, self.recipient)
        hidden = Channel.objects.create(name='Hidden', organization=self.outsider.organization)
        hidden.members.add(self.outsider)
        message = Message.objects.create(channel=source, sender=self.sender, content='Forward me')
        url = reverse('message-forward', args=[message.pk])
        key = str(uuid4())
        self.assertEqual(self.client.post(url, {'target_channel_id': hidden.pk, 'client_message_id': key}).status_code, 404)
        first = self.client.post(url, {'target_channel_id': target.pk, 'client_message_id': key})
        second = self.client.post(url, {'target_channel_id': target.pk, 'client_message_id': key})
        self.assertEqual(first.status_code, 201, first.data)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(first.data['id'], second.data['id'])
        self.assertEqual(Message.objects.get(channel=target).forwarded_from_id, message.pk)
