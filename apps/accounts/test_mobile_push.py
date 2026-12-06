from unittest.mock import patch

from django.test import override_settings
from django.urls import reverse
from rest_framework.test import APITestCase

from .models import Notification, PushDevice, User


@override_settings(SECURE_SSL_REDIRECT=False)
class MobilePushTests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='user')
        self.other = User.objects.create_user(username='other')
        self.token = 'ExpoPushToken[example_123]'
        self.url = reverse('user-push-device')
        self.client.force_authenticate(self.user)

    def test_registration_and_revocation_are_account_scoped(self):
        self.assertEqual(self.client.put(self.url, {'token': 'bad', 'platform': 'android'}).status_code, 400)
        self.assertEqual(self.client.put(self.url, {'token': self.token, 'platform': 'android'}).status_code, 204)
        self.client.force_authenticate(self.other)
        self.assertEqual(self.client.delete(self.url, {'token': self.token}).status_code, 204)
        self.assertEqual(PushDevice.objects.get(token=self.token).user, self.user)
        self.assertEqual(self.client.put(self.url, {'token': self.token, 'platform': 'android'}).status_code, 204)
        self.assertEqual(PushDevice.objects.get(token=self.token).user, self.other)
        self.assertEqual(self.client.delete(self.url, {'token': self.token}).status_code, 204)
        self.assertFalse(PushDevice.objects.exists())

    @patch('apps.accounts.push.requests.post')
    def test_notification_enqueues_push_after_commit_without_private_content(self, post):
        post.return_value.json.return_value = {'data': [{'status': 'ok'}]}
        PushDevice.objects.create(user=self.user, token=self.token, platform='android')
        with self.captureOnCommitCallbacks(execute=True):
            notice = Notification.notify(self.user, 'Private title', 'Private message', sender=self.other)
            post.assert_not_called()
        sent = post.call_args.kwargs['json'][0]
        self.assertEqual(sent['data']['notificationId'], str(notice.pk))
        self.assertEqual(sent['channelId'], 'activity')
        self.assertNotIn('Private', str(sent))

    @patch('apps.accounts.push.requests.post')
    def test_unregistered_device_is_removed(self, post):
        post.return_value.json.return_value = {'data': [{'status': 'error', 'details': {'error': 'DeviceNotRegistered'}}]}
        PushDevice.objects.create(user=self.user, token=self.token, platform='ios')
        with self.captureOnCommitCallbacks(execute=True):
            Notification.notify(self.user, 'Private title', 'Private message')
        self.assertFalse(PushDevice.objects.exists())
