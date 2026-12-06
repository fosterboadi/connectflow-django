from unittest.mock import patch
from uuid import uuid4

from cloudinary import CloudinaryResource
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.urls import reverse
from rest_framework.test import APITestCase

from apps.accounts.models import User
from apps.organizations.models import Organization
from .models import Attachment, Channel, Message


@override_settings(SECURE_SSL_REDIRECT=False)
class MobileChatMediaTests(APITestCase):
    def setUp(self):
        org = Organization.objects.create(name='Workspace', code='WORK')
        self.sender = User.objects.create_user(username='sender', organization=org)
        self.recipient = User.objects.create_user(username='recipient', organization=org)
        self.outsider = User.objects.create_user(username='outsider', organization=org)
        self.channel = Channel.objects.create(name='Private', organization=org, channel_type=Channel.ChannelType.PRIVATE)
        self.channel.members.add(self.sender, self.recipient)
        self.url = reverse('message-media')
        self.key = uuid4()

    def send_file(self, content_type='text/plain', **extra):
        return self.client.post(self.url, {
            'channel': self.channel.pk, 'client_message_id': self.key, 'content': 'Notes',
            'file': SimpleUploadedFile('sample', b'contents', content_type=content_type),
            **extra,
        }, format='multipart')

    @patch('cloudinary.uploader.upload_resource', return_value=CloudinaryResource('notes', resource_type='raw'))
    def test_retry_uploads_once_and_only_channel_members_can_read(self, upload):
        self.client.force_authenticate(self.outsider)
        self.assertEqual(self.send_file().status_code, 404)
        upload.assert_not_called()
        self.client.force_authenticate(self.sender)
        first = self.send_file()
        second = self.send_file()
        self.assertEqual(first.status_code, 201, first.data)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(first.data['id'], second.data['id'])
        self.assertTrue(first.data['attachments'][0]['url'].startswith('https://'))
        self.assertEqual(Attachment.objects.count(), 1)
        upload.assert_called_once()

        url = reverse('message-detail', args=[first.data['id']])
        self.client.force_authenticate(self.recipient)
        self.assertEqual(self.client.get(url).status_code, 200)
        self.client.force_authenticate(self.outsider)
        self.assertEqual(self.client.get(url).status_code, 404)

    @patch('cloudinary.uploader.upload_resource', return_value=CloudinaryResource('voice', resource_type='video'))
    def test_voice_saves_duration_and_requires_audio(self, upload):
        self.client.force_authenticate(self.sender)
        self.assertEqual(self.send_file(voice_duration=4).status_code, 400)
        response = self.send_file('audio/mp4', voice_duration=4)
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data['voice_duration'], 4)
        self.assertEqual(response.data['message_type'], Message.MessageType.VOICE)
        self.assertTrue(response.data['voice_message_url'].startswith('https://'))
        upload.assert_called_once()
