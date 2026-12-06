from django.test import override_settings
from django.urls import reverse
from rest_framework.test import APITestCase

from apps.chat_channels.models import Channel
from apps.organizations.models import Organization, SharedProject
from .models import User


@override_settings(SECURE_SSL_REDIRECT=False)
class MobileWorkspaceSearchTests(APITestCase):
    def setUp(self):
        org = Organization.objects.create(name='Workspace', code='WORK')
        external = Organization.objects.create(name='External', code='EXTERNAL')
        self.user = User.objects.create_user(username='member', organization=org)
        self.colleague = User.objects.create_user(username='planning_colleague', email='colleague@example.com', organization=org)
        self.outsider = User.objects.create_user(username='planning_outsider', organization=external)
        self.client.force_authenticate(self.user)
        self.project = SharedProject.objects.create(name='Planning project', host_organization=org)
        self.project.members.add(self.user)
        self.hidden_project = SharedProject.objects.create(name='Hidden planning project', host_organization=org)
        self.channel = Channel.objects.create(name='planning-visible', organization=org, is_private=True)
        self.channel.members.add(self.user)
        self.hidden_channel = Channel.objects.create(name='planning-private', organization=org, is_private=True)

    def test_only_visible_records_are_returned(self):
        response = self.client.get(reverse('user-workspace-search'), {'q': 'planning'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            {(item['kind'], item['id']) for item in response.data['results']},
            {('person', str(self.colleague.pk)), ('channel', str(self.channel.pk)), ('project', str(self.project.pk))},
        )

    def test_profile_only_returns_directory_fields_for_same_organization(self):
        profile = reverse('user-directory-profile', args=[self.colleague.pk])
        self.assertEqual(set(self.client.get(profile).data), {'id', 'username', 'full_name', 'professional_role', 'bio'})
        self.assertEqual(self.client.get(reverse('user-directory-profile', args=[self.outsider.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse('user-directory-profile', args=['bad-id'])).status_code, 404)

    def test_membership_changes_are_admin_only_and_removal_blocks_shared_code(self):
        membership = reverse('user-membership', args=[self.colleague.pk])
        self.assertEqual(self.client.patch(membership, {'role': 'TEAM_MANAGER'}).status_code, 403)
        self.user.role = User.Role.ORG_ADMIN
        self.user.save(update_fields=['role'])
        self.assertEqual(self.client.patch(membership, {'role': 'SUPER_ADMIN'}).status_code, 400)
        self.assertEqual(self.client.patch(membership, {'role': 'TEAM_MANAGER'}).status_code, 200)
        self.channel.members.add(self.colleague)
        self.project.members.add(self.colleague)
        self.assertEqual(self.client.delete(reverse('user-membership', args=[self.user.pk])).status_code, 403)
        self.assertEqual(self.client.delete(membership).status_code, 204)
        self.colleague.refresh_from_db()
        self.assertIsNone(self.colleague.organization_id)
        self.assertFalse(self.channel.members.filter(pk=self.colleague.pk).exists())
        self.assertFalse(self.project.members.filter(pk=self.colleague.pk).exists())
        self.colleague.email_verified = True
        self.colleague.save(update_fields=['email_verified'])
        self.client.force_authenticate(self.colleague)
        self.assertEqual(self.client.post(reverse('user-workspace'), {'code': 'WORK'}).status_code, 403)

        with override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend'):
            self.client.force_authenticate(self.user)
            invited = self.client.post(reverse('user-invite-member'), {'email': 'colleague@example.com'})
            self.assertEqual(invited.status_code, 200, invited.data)
        self.client.force_authenticate(self.colleague)
        self.assertEqual(self.client.post(reverse('user-workspace'), {'code': 'WORK'}).status_code, 200)
