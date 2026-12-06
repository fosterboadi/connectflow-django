from django.test import override_settings
from django.urls import reverse
from rest_framework.test import APITestCase

from apps.accounts.models import User
from .models import Organization, ProjectTask, SharedProject


@override_settings(SECURE_SSL_REDIRECT=False)
class MobileProjectTaskTests(APITestCase):
    def setUp(self):
        org = Organization.objects.create(name='Workspace', code='WORK')
        self.owner = User.objects.create_user(username='owner', organization=org)
        self.member = User.objects.create_user(username='member', organization=org)
        self.outsider = User.objects.create_user(username='outsider')
        self.project = SharedProject.objects.create(name='First', host_organization=org, created_by=self.owner)
        self.another = SharedProject.objects.create(name='Second', host_organization=org)
        self.project.members.add(self.owner, self.member)
        self.another.members.add(self.owner)
        self.task = ProjectTask.objects.create(project=self.project, creator=self.owner, title='First task')
        ProjectTask.objects.create(project=self.another, creator=self.owner, title='Second task')

    def test_project_filter(self):
        self.client.force_authenticate(self.owner)
        url = reverse('project-task-list')
        response = self.client.get(url, {'project': self.project.pk})
        results = response.data['results'] if isinstance(response.data, dict) else response.data
        self.assertEqual([task['title'] for task in results], ['First task'])
        self.assertEqual(self.client.get(url, {'project': 'invalid'}).status_code, 400)

    def test_status_respects_membership_and_web_edit_roles(self):
        url = reverse('project-task-detail', args=[self.task.pk])
        self.client.force_authenticate(self.outsider)
        self.assertEqual(self.client.patch(url, {'status': 'COMPLETED'}).status_code, 404)
        self.client.force_authenticate(self.member)
        self.assertEqual(self.client.patch(url, {'status': 'COMPLETED'}).status_code, 403)
        self.task.assigned_to = self.member
        self.task.save(update_fields=['assigned_to'])
        self.assertEqual(self.client.patch(url, {'status': 'COMPLETED'}).status_code, 200)
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, 'COMPLETED')
