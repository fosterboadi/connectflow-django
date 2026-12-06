from django.test import override_settings
from django.urls import reverse
from rest_framework.test import APITestCase

from apps.organizations.models import Organization, SharedProject
from .models import User


@override_settings(SECURE_SSL_REDIRECT=False)
class WorkspaceOnboardingTests(APITestCase):
    def setUp(self):
        self.host = Organization.objects.create(name='Host workspace', code='HOST')
        self.other = Organization.objects.create(name='Partner workspace', code='PARTNER')
        self.member = User.objects.create_user(username='member', email_verified=True)
        self.client.force_authenticate(self.member)
        self.workspace_url = reverse('user-workspace')
        self.join_url = reverse('project-join')
        self.project = SharedProject.objects.create(name='Delivery', host_organization=self.host)

    def test_workspace_join_is_repeatable_but_cannot_switch_organizations(self):
        self.assertEqual(self.client.get(reverse('user-me')).data['organization'], None)
        for _ in range(2):
            response = self.client.post(self.workspace_url, {'code': 'HOST'})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(str(response.data['organization']), str(self.host.pk))
        self.assertEqual(self.client.post(self.workspace_url, {'code': 'PARTNER'}).status_code, 409)
        self.assertEqual(self.client.post(reverse('user-list'), {'username': 'unwanted'}).status_code, 405)

    def test_rejects_unverified_email_and_invalid_code(self):
        self.assertEqual(self.client.post(self.workspace_url, {'code': 'INVALID'}).status_code, 400)
        self.member.email_verified = False
        self.member.save(update_fields=['email_verified'])
        self.assertEqual(self.client.post(self.workspace_url, {'code': 'HOST'}).status_code, 403)
        self.assertEqual(self.client.post(self.workspace_url, {'name': 'New'}).status_code, 403)

    def test_organization_creation_assigns_admin(self):
        response = self.client.post(self.workspace_url, {'name': 'New workspace'})
        self.assertEqual(response.status_code, 200)
        self.member.refresh_from_db()
        self.assertEqual(self.member.organization.name, 'New workspace')
        self.assertEqual(self.member.role, User.Role.ORG_ADMIN)

    def test_project_join_requires_host_or_guest_or_organization_admin(self):
        code = {'access_code': self.project.access_code}
        self.assertEqual(self.client.post(self.join_url, code).status_code, 403)
        self.client.post(self.workspace_url, {'code': 'PARTNER'})
        self.assertEqual(self.client.post(self.join_url, code).status_code, 403)

        self.member.role = User.Role.ORG_ADMIN
        self.member.save(update_fields=['role'])
        self.assertEqual(self.client.post(self.join_url, code).status_code, 200)
        self.assertTrue(self.project.guest_organizations.filter(pk=self.other.pk).exists())
        self.assertTrue(self.project.members.filter(pk=self.member.pk).exists())

    def test_host_member_can_join_and_open_project(self):
        self.client.post(self.workspace_url, {'code': 'HOST'})
        self.assertEqual(self.client.post(self.join_url, {'access_code': self.project.access_code}).status_code, 200)
        self.assertEqual(self.client.get(reverse('project-detail', args=[self.project.pk])).status_code, 200)
