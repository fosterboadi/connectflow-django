from django.test import override_settings
from django.urls import reverse
from rest_framework.test import APITestCase

from apps.accounts.models import Notification, User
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

    def test_assignments_are_scoped_to_project_members(self):
        self.client.force_authenticate(self.owner)
        members = self.client.get(reverse('project-members', args=[self.project.pk]))
        self.assertEqual({member['id'] for member in members.data}, {self.owner.pk, self.member.pk})
        url = reverse('project-task-detail', args=[self.task.pk])
        self.assertEqual(self.client.patch(url, {'assigned_to': self.outsider.pk}).status_code, 400)
        response = self.client.patch(url, {'assigned_to': self.member.pk})
        self.assertEqual(response.status_code, 200)
        self.task.refresh_from_db()
        self.assertEqual(self.task.assigned_to_id, self.member.pk)
        self.client.force_authenticate(self.outsider)
        self.assertEqual(self.client.get(reverse('project-members', args=[self.project.pk])).status_code, 404)

    def test_milestone_completion_can_be_retried_and_reopened(self):
        self.client.force_authenticate(self.member)
        response = self.client.post(reverse('project-milestone-list'), {
            'project': self.project.pk, 'title': 'Start delivery', 'target_date': '2027-01-15',
        })
        self.assertEqual(response.status_code, 201, response.data)
        url = reverse('project-milestone-detail', args=[response.data['id']])
        first_completion = self.client.patch(url, {'is_completed': True})
        self.assertEqual(first_completion.status_code, 200, first_completion.data)
        self.assertIsNotNone(first_completion.data['completed_at'])
        retry = self.client.patch(url, {'is_completed': True})
        self.assertEqual(retry.data['completed_at'], first_completion.data['completed_at'])
        reopened = self.client.patch(url, {'is_completed': False})
        self.assertIsNone(reopened.data['completed_at'])
        self.client.force_authenticate(self.outsider)
        self.assertEqual(self.client.patch(url, {'is_completed': True}).status_code, 404)

    def test_meeting_schedule_is_scoped_and_only_managers_can_change_it(self):
        self.client.force_authenticate(self.owner)
        url = reverse('project-meeting-list')
        payload = {
            'project': self.project.pk,
            'title': 'Planning',
            'start_time': '2027-01-15T09:00:00Z',
            'end_time': '2027-01-15T10:00:00Z',
            'meeting_link': 'https://example.com/room',
        }
        invalid = self.client.post(url, {**payload, 'end_time': '2027-01-15T08:00:00Z'})
        self.assertEqual(invalid.status_code, 400, invalid.data)
        with self.captureOnCommitCallbacks(execute=True):
            created = self.client.post(url, payload)
        self.assertEqual(created.status_code, 201, created.data)
        self.assertTrue(Notification.objects.filter(recipient=self.member, title='Meeting scheduled: Planning').exists())
        detail = reverse('project-meeting-detail', args=[created.data['id']])
        self.assertEqual(self.client.patch(detail, {'title': 'Updated'}).status_code, 200)
        self.client.force_authenticate(self.member)
        listed = self.client.get(url, {'project': self.project.pk})
        results = listed.data['results'] if isinstance(listed.data, dict) else listed.data
        self.assertEqual([meeting['title'] for meeting in results], ['Updated'])
        self.assertFalse(results[0]['can_manage'])
        self.assertEqual(self.client.patch(detail, {'title': 'Unauthorized'}).status_code, 403)
        self.assertEqual(self.client.delete(detail).status_code, 403)
        self.client.force_authenticate(self.outsider)
        self.assertEqual(self.client.get(detail).status_code, 404)
        self.client.force_authenticate(self.owner)
        self.assertEqual(self.client.delete(detail).status_code, 204)
