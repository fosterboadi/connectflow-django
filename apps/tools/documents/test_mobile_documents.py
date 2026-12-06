from tempfile import TemporaryDirectory

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from rest_framework.test import APITestCase

from apps.organizations.models import Organization
from .models import Document


class MobileDocumentTests(APITestCase):
    def setUp(self):
        user = get_user_model()
        workspace = Organization.objects.create(name='Docs', code='DOCS')
        other_workspace = Organization.objects.create(name='Other', code='OTHER')
        self.owner = user.objects.create_user(username='owner', organization=workspace)
        self.member = user.objects.create_user(username='member', organization=workspace)
        self.outsider = user.objects.create_user(username='outsider', organization=other_workspace)
        media = TemporaryDirectory()
        self.addCleanup(media.cleanup)
        config = self.settings(
            MEDIA_ROOT=media.name,
            SECURE_SSL_REDIRECT=False,
            STORAGES={
                'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
                'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
            },
        )
        config.enable()
        self.addCleanup(config.disable)
        self.client.force_authenticate(self.owner)

    def upload(self, folder=None):
        data = {'title': 'Guide', 'file': SimpleUploadedFile('guide.txt', b'first')}
        if folder:
            data['folder'] = folder
        result = self.client.post(reverse('document-upload'), data, format='multipart')
        self.assertEqual(result.status_code, 201, getattr(result, 'data', result.content))
        return result.data

    def test_browse_nested_documents(self):
        folders = reverse('folder-list')
        parent = self.client.post(folders, {'name': 'Guides'}, format='json').data['id']
        child = self.client.post(folders, {'name': 'Policies', 'parent': parent}, format='json').data['id']
        nested = self.upload(child)['id']
        root = self.upload()['id']
        self.assertEqual([x['id'] for x in self.client.get(folders, {'parent': 'root'}).data], [parent])
        self.assertEqual([x['id'] for x in self.client.get(folders, {'parent': parent}).data], [child])
        documents = reverse('document-list')
        self.assertEqual([x['id'] for x in self.client.get(documents, {'folder': 'root'}).data], [root])
        self.assertEqual([x['id'] for x in self.client.get(documents, {'folder': child}).data], [nested])
        self.assertEqual(self.client.get(documents, {'folder': 'invalid'}).status_code, 400)
        self.assertEqual(self.client.patch(reverse('folder-detail', args=[parent]), {'parent': child}).status_code, 400)

    def test_version_history_and_download_permissions(self):
        document = self.upload()
        initial = document['latest_version']['id']
        upload = reverse('document-upload-version', args=[document['id']])
        self.client.force_authenticate(self.member)
        self.assertEqual(self.client.post(upload, {'file': SimpleUploadedFile('guide.txt', b'blocked')}).status_code, 403)

        self.client.force_authenticate(self.owner)
        result = self.client.post(upload, {'file': SimpleUploadedFile('guide.txt', b'second'), 'change_log': 'Updated'}, format='multipart')
        self.assertEqual(result.status_code, 201, getattr(result, 'data', result.content))
        latest = result.data['id']
        self.assertEqual(str(Document.objects.get(pk=document['id']).current_version_id), latest)
        download = reverse('document-version-download', args=[latest])

        self.client.force_authenticate(self.member)
        history = self.client.get(reverse('document-version-list'), {'document': document['id']})
        self.assertEqual([version['id'] for version in history.data], [latest, initial])
        response = self.client.get(download)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(b''.join(response.streaming_content), b'second')
        self.assertEqual(response['Cache-Control'], 'private, no-store')

        self.client.force_authenticate(self.outsider)
        self.assertEqual(self.client.get(download).status_code, 404)
        self.client.force_authenticate(None)
        self.assertEqual(self.client.get(download).status_code, 401)
