from unittest.mock import patch

from cloudinary import CloudinaryResource
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.urls import reverse
from rest_framework.test import APITestCase

from apps.accounts.models import User
from .models import Organization, ProjectFile, SharedProject


@override_settings(SECURE_SSL_REDIRECT=False)
class MobileProjectFileTests(APITestCase):
    def setUp(self):
        org = Organization.objects.create(name='Workspace', code='WORK')
        self.owner = User.objects.create_user(username='owner', organization=org)
        self.member = User.objects.create_user(username='member', organization=org)
        self.outsider = User.objects.create_user(username='outsider', organization=org)
        self.project = SharedProject.objects.create(name='Delivery', host_organization=org, created_by=self.owner)
        self.project.members.add(self.owner, self.member)
        self.url = reverse('project-file-list')

    def upload(self):
        return self.client.post(self.url, {
            'project': self.project.pk,
            'name': 'Notes',
            'file': SimpleUploadedFile('notes.txt', b'project notes', content_type='text/plain'),
        }, format='multipart')

    @patch('cloudinary.uploader.destroy')
    @patch('cloudinary.uploader.upload_resource', return_value=CloudinaryResource('project-notes', resource_type='raw'))
    def test_project_scoping_and_upload_delete_permissions(self, upload_resource, destroy):
        self.client.force_authenticate(self.outsider)
        self.assertEqual(self.upload().status_code, 400)
        upload_resource.assert_not_called()
        self.client.force_authenticate(self.owner)
        created = self.upload()
        self.assertEqual(created.status_code, 201, created.data)
        self.assertTrue(created.data['file_url'].startswith('https://'))
        self.assertNotIn('file', created.data)
        upload_resource.assert_called_once()

        file_url = reverse('project-file-detail', args=[created.data['id']])
        self.client.force_authenticate(self.member)
        self.assertEqual(self.client.get(file_url).status_code, 200)
        self.assertEqual(self.client.delete(file_url).status_code, 403)
        self.client.force_authenticate(self.outsider)
        self.assertEqual(self.client.get(file_url).status_code, 404)
        self.client.force_authenticate(self.owner)
        self.assertEqual(self.client.delete(file_url).status_code, 204)
        destroy.assert_called_once()
        self.assertFalse(ProjectFile.objects.exists())

    @patch.object(Organization, 'get_storage_usage', return_value=50)
    @patch('cloudinary.uploader.upload_resource')
    def test_storage_limit_is_checked_before_cloud_upload(self, upload_resource, storage):
        self.client.force_authenticate(self.owner)
        self.assertEqual(self.upload().status_code, 400)
        upload_resource.assert_not_called()
