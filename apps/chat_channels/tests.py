from django.test import TestCase
from django.contrib.auth import get_user_model
from apps.organizations.models import Organization
from apps.chat_channels.models import Channel, Message, MessageReaction
from apps.chat_channels.serializers import MessageReactionSerializer
from rest_framework.test import APIClient
from rest_framework import status
import uuid
import asyncio
from unittest.mock import patch
from asgiref.sync import async_to_sync
from channels.layers import InMemoryChannelLayer

User = get_user_model()

class PinMessageTests(TestCase):
    def setUp(self):
        # Create user
        self.user = User.objects.create_user(
            username='testuser',
            email='test@example.com',
            password='password123',
            first_name='Test',
            last_name='User',
            email_verified=True,
        )
        
        # Create organization
        self.org = Organization.objects.create(
            name='Test Org',
            code='test-org-123',
        )
        self.user.organization = self.org
        self.user.save()
        
        # Create channel
        self.channel = Channel.objects.create(
            name='general',
            organization=self.org,
            channel_type=Channel.ChannelType.TEAM,
            created_by=self.user
        )
        self.channel.members.add(self.user)
        
        # Create message
        self.message = Message.objects.create(
            channel=self.channel,
            sender=self.user,
            content="Hello world"
        )
        
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)
        self.url = f'/api/v1/messages/{self.message.id}/pin/'

    def test_send_retry_returns_original_message_without_rebroadcasting(self):
        retry_id = str(uuid.uuid4())
        payload = {'channel': str(self.channel.pk), 'content': 'Send once', 'client_message_id': retry_id}

        with self.captureOnCommitCallbacks() as callbacks:
            first = self.client.post('/api/v1/messages/', payload, format='json')
            retry = self.client.post('/api/v1/messages/', payload, format='json')

        self.assertEqual(first.status_code, 201)
        self.assertEqual(retry.status_code, 200)
        self.assertEqual(first.data['id'], retry.data['id'])
        self.assertEqual(Message.objects.filter(client_message_id=retry_id).count(), 1)
        self.assertEqual(len(callbacks), 1)

    def test_inbox_shows_preview_unread_count_and_replies(self):
        from django.urls import reverse

        teammate = User.objects.create_user(username='teammate', email='teammate@example.com')
        self.channel.members.add(teammate)
        reply = Message.objects.create(
            channel=self.channel, sender=teammate, content='A reply', parent_message=self.message,
        )
        channel_url = reverse('channel-detail', args=[self.channel.pk])
        timeline_url = reverse('channel-messages', args=[self.channel.pk])
        mark_url = reverse('channel-mark-read', args=[self.channel.pk])

        channel = self.client.get(channel_url).data
        self.assertEqual(channel['last_message']['content'], 'A reply')
        self.assertEqual(channel['unread_count'], 1)
        self.assertEqual([item['id'] for item in self.client.get(timeline_url).data], [str(self.message.pk)])
        self.assertEqual(
            [item['id'] for item in self.client.get(timeline_url, {'include_replies': 'true'}).data],
            [str(self.message.pk), str(reply.pk)],
        )
        self.assertEqual(self.client.post(mark_url, {'message_id': str(reply.pk)}).status_code, 204)
        self.assertEqual(self.client.post(mark_url, {'message_id': str(reply.pk)}).status_code, 204)
        self.assertEqual(self.client.get(channel_url).data['unread_count'], 0)

    def test_pin_message(self):
        response = self.client.post(self.url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertTrue(response.data['is_pinned'])
        
        self.message.refresh_from_db()
        self.assertTrue(self.message.is_pinned)

    def test_rest_reply_publishes_saved_message_to_chat_group(self):
        layer = InMemoryChannelLayer()
        subscriber = async_to_sync(layer.new_channel)()
        async_to_sync(layer.group_add)(f'chat_{self.channel.pk}', subscriber)

        with patch('apps.chat_channels.api_views.get_channel_layer', return_value=layer):
            with self.captureOnCommitCallbacks(execute=True) as callbacks:
                response = self.client.post('/api/v1/messages/', {
                    'channel': str(self.channel.pk),
                    'content': 'Reply from mobile',
                    'parent_message': str(self.message.pk),
                }, format='json')

        self.assertEqual(response.status_code, status.HTTP_201_CREATED, response.data)
        self.assertEqual(len(callbacks), 1)
        async def receive():
            return await asyncio.wait_for(layer.receive(subscriber), timeout=1)

        event = async_to_sync(receive)()
        self.assertEqual(event['type'], 'chat_message')
        self.assertEqual(event['message_id'], response.data['id'])
        self.assertEqual(event['parent_details']['id'], str(self.message.pk))
        self.assertEqual(event['message'], 'Reply from mobile')

    def test_rest_rejects_parent_from_another_channel(self):
        other_channel = Channel.objects.create(
            name='other',
            organization=self.org,
            channel_type=Channel.ChannelType.TEAM,
            created_by=self.user,
        )
        other_channel.members.add(self.user)
        with self.captureOnCommitCallbacks() as callbacks:
            response = self.client.post('/api/v1/messages/', {
                'channel': str(other_channel.pk),
                'content': 'Reply in the wrong channel',
                'parent_message': str(self.message.pk),
            }, format='json')

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('parent_message', response.data)
        self.assertFalse(callbacks)

    def test_unpin_message(self):
        self.message.is_pinned = True
        self.message.save()
        
        response = self.client.post(self.url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertFalse(response.data['is_pinned'])
        
        self.message.refresh_from_db()
        self.assertFalse(self.message.is_pinned)

    def test_broadcast_chat_message_integrity(self):
        """
        Ensure _broadcast handles chat_message event without KeyError
        (specifically validating sender_details['full_name']).
        """
        from apps.chat_channels.api_views import MessageViewSet
        viewset = MessageViewSet()
        viewset.request = type('obj', (object,), {'user': self.user})
        
        try:
            viewset._broadcast(self.message, 'chat_message')
        except KeyError as e:
            self.fail(f"_broadcast raised KeyError: {e}")
        except Exception as e:
            self.fail(f"_broadcast raised unexpected exception: {e}")

    def test_web_delete_soft_deletes_message(self):
        self.client.force_login(self.user)
        response = self.client.post(
            f'/channels/message/{self.message.id}/delete/',
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertTrue(
            Message.all_objects.filter(id=self.message.id, is_deleted=True).exists()
        )
        self.assertFalse(Message.objects.filter(id=self.message.id).exists())

    def test_reaction_serializer_accepts_message_reference(self):
        serializer = MessageReactionSerializer(
            data={'message': str(self.message.id), 'emoji': '👍'},
        )

        self.assertTrue(serializer.is_valid(), serializer.errors)
        reaction = serializer.save(user=self.user)
        self.assertEqual(reaction.message_id, self.message.id)
