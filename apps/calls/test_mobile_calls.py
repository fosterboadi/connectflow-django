from unittest.mock import patch

from asgiref.sync import async_to_sync
from channels.testing import WebsocketCommunicator
from django.contrib.auth import get_user_model
from django.test import TransactionTestCase, override_settings
from django.urls import reverse
from rest_framework.test import APIClient

from apps.accounts.models import Notification
from apps.chat_channels.models import Call, Channel
from apps.organizations.models import Organization
from connectflow.asgi import application
from .socket_ticket import ticket_user_id


@override_settings(
    SECURE_SSL_REDIRECT=False,
    CHANNEL_LAYERS={'default': {'BACKEND': 'channels.layers.InMemoryChannelLayer'}},
)
class MobileCallTests(TransactionTestCase):
    def setUp(self):
        org = Organization.objects.create(name='Calls', code='CALLS')
        users = get_user_model().objects
        self.host = users.create_user(username='host', organization=org)
        self.guest = users.create_user(username='guest', organization=org)
        self.other = users.create_user(username='other', organization=org)
        self.channel = Channel.objects.create(
            name='Call channel', organization=org, created_by=self.host, channel_type=Channel.ChannelType.PRIVATE,
        )
        self.channel.members.add(self.host, self.guest)
        self.host_client = APIClient()
        self.guest_client = APIClient()
        self.host_client.force_authenticate(self.host)
        self.guest_client.force_authenticate(self.guest)

    @patch('apps.accounts.push.deliver_activity_push')
    def test_invited_mobile_users_can_join_and_relay_signaling(self, push):
        created = self.host_client.post(reverse('call-start'), {'channel': self.channel.pk, 'call_type': 'VIDEO'}, format='json')
        self.assertEqual(created.status_code, 201, created.data)
        call_id = created.data['id']
        invitation = Notification.objects.get(recipient=self.guest, notification_type='CALL')
        self.assertEqual(invitation.link, reverse('calls:call_room', args=[call_id]))
        join = reverse('call-join', args=[call_id])
        outsider = APIClient()
        outsider.force_authenticate(self.other)
        self.assertEqual(outsider.post(join).status_code, 404)
        host_ticket = self.host_client.post(join).data['protocol']
        guest_ticket = self.guest_client.post(join).data['protocol']
        self.assertIsNone(ticket_user_id(guest_ticket, self.channel.pk))
        self.assertEqual(self.guest_client.post(reverse('call-end', args=[call_id])).status_code, 403)

        async def relay():
            path = f'/ws/call/{call_id}/'
            host = WebsocketCommunicator(application, path, subprotocols=[host_ticket])
            guest = WebsocketCommunicator(application, path, subprotocols=[guest_ticket])
            self.assertEqual(await host.connect(), (True, host_ticket))
            self.assertEqual(await guest.connect(), (True, guest_ticket))
            try:
                self.assertEqual((await host.receive_json_from())['user_id'], str(self.host.pk))
                self.assertEqual((await host.receive_json_from())['user_id'], str(self.guest.pk))
                self.assertEqual((await guest.receive_json_from())['type'], 'user_joined')
                await host.send_json_to({'type': 'offer', 'to_user_id': str(self.guest.pk), 'offer': {'type': 'offer', 'sdp': 'test'}})
                received = await guest.receive_json_from()
                self.assertEqual(received['type'], 'webrtc_offer')
                self.assertEqual(received['from_user_id'], str(self.host.pk))
            finally:
                await guest.disconnect()
                await host.disconnect()

        async_to_sync(relay)()
        self.assertEqual(self.host_client.post(reverse('call-end', args=[call_id])).data['status'], Call.CallStatus.ENDED)
        self.assertEqual(self.guest_client.post(join).status_code, 400)

    @patch('apps.accounts.push.deliver_activity_push')
    def test_rejecting_last_invite_ends_ringing_call(self, push):
        created = self.host_client.post(reverse('call-start'), {'channel': self.channel.pk, 'call_type': 'AUDIO'}, format='json')
        self.assertEqual(created.status_code, 201, created.data)
        result = self.guest_client.post(reverse('call-reject', args=[created.data['id']]))
        self.assertEqual(result.status_code, 200, result.data)
        self.assertEqual(result.data['status'], Call.CallStatus.REJECTED)
