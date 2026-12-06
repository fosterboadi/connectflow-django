from unittest.mock import patch

from asgiref.sync import async_to_sync, sync_to_async
from channels.testing import WebsocketCommunicator
from django.contrib.auth import get_user_model
from django.test import TransactionTestCase, override_settings
from django.urls import reverse
from rest_framework.test import APIClient

from apps.organizations.models import Organization
from connectflow.asgi import application

from .models import Channel


@override_settings(CHANNEL_LAYERS={'default': {'BACKEND': 'channels.layers.InMemoryChannelLayer'}})
class SocketTicketTests(TransactionTestCase):
    def setUp(self):
        org = Organization.objects.create(name='Socket tests', code='socket-tests')
        users = get_user_model().objects
        self.sender = users.create_user(username='sender', email='sender@example.com', organization=org)
        self.receiver = users.create_user(username='receiver', email='receiver@example.com', organization=org)
        self.channel = Channel.objects.create(
            name='Chat', organization=org, created_by=self.sender, channel_type=Channel.ChannelType.PRIVATE,
        )
        self.channel.members.add(self.sender, self.receiver)
        self.ticket_url = reverse('channel-socket-ticket', args=[self.channel.pk])
        self.socket_path = f'/ws/chat/{self.channel.pk}/'
        self.sender_api = APIClient()
        self.sender_api.force_authenticate(self.sender)
        self.receiver_api = APIClient()
        self.receiver_api.force_authenticate(self.receiver)

    def test_signed_clients_receive_a_committed_message_and_catch_up(self):
        sender_ticket = self.sender_api.post(self.ticket_url).data['protocol']
        receiver_ticket = self.receiver_api.post(self.ticket_url).data['protocol']

        async def verify():
            sender = WebsocketCommunicator(application, self.socket_path, subprotocols=[sender_ticket])
            receiver = WebsocketCommunicator(application, self.socket_path, subprotocols=[receiver_ticket])
            self.assertEqual(await sender.connect(), (True, sender_ticket))
            self.assertEqual(await receiver.connect(), (True, receiver_ticket))
            try:
                response = await sync_to_async(self.sender_api.post)('/api/v1/messages/', {
                    'channel': str(self.channel.pk), 'content': 'Delivered after commit',
                }, format='json')
                self.assertEqual(response.status_code, 201, response.data)
                for _ in range(3):
                    event = await receiver.receive_json_from()
                    if event['type'] == 'chat_message':
                        break
                self.assertEqual(event['message_id'], response.data['id'])
            finally:
                await receiver.disconnect()
                await sender.disconnect()

        async_to_sync(verify)()
        timeline = self.receiver_api.get(reverse('channel-messages', args=[self.channel.pk]))
        self.assertEqual(timeline.status_code, 200)
        self.assertEqual(timeline.data[0]['content'], 'Delivered after commit')

    def test_expired_and_revoked_tickets_cannot_join(self):
        with patch('django.core.signing.time.time', return_value=1000):
            expired = self.receiver_api.post(self.ticket_url).data['protocol']
        revoked = self.receiver_api.post(self.ticket_url).data['protocol']
        self.channel.members.remove(self.receiver)
        self.assertEqual(self.receiver_api.post(self.ticket_url).status_code, 404)

        async def verify():
            for protocol in (expired, revoked):
                socket = WebsocketCommunicator(application, self.socket_path, subprotocols=[protocol])
                self.assertFalse((await socket.connect())[0])
                await socket.disconnect()

        async_to_sync(verify)()

    def test_already_connected_socket_stops_receiving_after_membership_removal(self):
        from channels.layers import get_channel_layer
        from apps.organizations.member_access import remove_workspace_member

        self.sender.role = 'ORG_ADMIN'
        self.sender.save(update_fields=['role'])
        ticket = self.receiver_api.post(self.ticket_url).data['protocol']

        async def verify():
            socket = WebsocketCommunicator(application, self.socket_path, subprotocols=[ticket])
            self.assertEqual(await socket.connect(), (True, ticket))
            try:
                presence = await socket.receive_json_from()
                self.assertEqual(presence['type'], 'presence')
                await sync_to_async(remove_workspace_member)(self.sender, self.receiver.pk)
                await get_channel_layer().group_send(f'chat_{self.channel.pk}', {
                    'type': 'message_update', 'message_id': 'test', 'message': 'After removal',
                })
                event = await socket.receive_output()
                self.assertEqual(event, {'type': 'websocket.close', 'code': 4403})
            finally:
                await socket.disconnect()

        async_to_sync(verify)()
