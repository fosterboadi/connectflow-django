from django.test import override_settings
from django.urls import reverse
from rest_framework.test import APITestCase

from apps.accounts.models import User
from apps.chat_channels.models import Channel, Message
from .models import Organization, SharedProject


@override_settings(SECURE_SSL_REDIRECT=False)
class ProjectOffboardingTests(APITestCase):
    def setUp(self):
        org = Organization.objects.create(name='Host', code='HOST')
        guest = Organization.objects.create(name='Guest', code='GUEST')
        self.admin = User.objects.create_user(username='admin', organization=org, role=User.Role.ORG_ADMIN)
        self.member = User.objects.create_user(username='guest', organization=guest, email_verified=True)
        self.project = SharedProject.objects.create(name='Delivery', host_organization=org, created_by=self.admin)
        self.project.guest_organizations.add(guest)
        self.project.members.add(self.admin, self.member)
        self.project_channel = Channel.objects.create(name='Project', organization=org, shared_project=self.project)
        self.breakout = Channel.objects.create(
            name='Breakout', organization=guest, parent_channel=self.project_channel, channel_type=Channel.ChannelType.BREAKOUT,
        )
        self.breakout.members.add(self.member)
        self.other_channel = Channel.objects.create(name='Workspace', organization=guest)
        self.other_channel.members.add(self.member)
        self.message = Message.objects.create(channel=self.project_channel, sender=self.admin, content='Project message')
        self.operation = reverse('project-change-membership', args=[self.project.pk])
        self.details = reverse('project-membership', args=[self.project.pk])

    def test_remove_and_restore_preserve_unrelated_workspace_access(self):
        self.client.force_authenticate(self.member)
        self.assertEqual(self.client.get(self.details).data['removed'], [])
        self.assertEqual(self.client.post(self.operation, {'member_id': self.admin.pk, 'decision': 'remove'}).status_code, 403)
        self.client.force_authenticate(self.admin)
        for _ in range(2):
            self.assertEqual(self.client.post(self.operation, {'member_id': self.member.pk, 'decision': 'remove'}).status_code, 200)
        self.assertEqual(self.client.get(self.details).data['removed'][0]['id'], self.member.pk)

        self.client.force_authenticate(self.member)
        for channel in (self.project_channel, self.breakout):
            self.assertEqual(self.client.get(reverse('channel-detail', args=[channel.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse('message-detail', args=[self.message.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse('channel-detail', args=[self.other_channel.pk])).status_code, 200)
        self.assertEqual(self.client.post(reverse('project-join'), {'access_code': self.project.access_code}).status_code, 403)

        self.client.force_authenticate(self.admin)
        self.assertEqual(self.client.post(self.operation, {'member_id': self.member.pk, 'decision': 'restore'}).status_code, 200)
        self.client.force_authenticate(self.member)
        self.assertEqual(self.client.get(reverse('project-detail', args=[self.project.pk])).status_code, 200)
        self.assertEqual(self.client.get(reverse('channel-detail', args=[self.project_channel.pk])).status_code, 200)
