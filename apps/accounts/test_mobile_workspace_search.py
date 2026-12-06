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
        self.colleague = User.objects.create_user(username='planning_colleague', organization=org)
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
