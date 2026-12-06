from django.test import override_settings
from django.urls import reverse
from rest_framework.test import APITestCase

from apps.accounts.models import User
from apps.organizations.models import Organization
from .models import Announcement, AnnouncementReadReceipt


@override_settings(SECURE_SSL_REDIRECT=False)
class MobileAcknowledgementTests(APITestCase):
    def setUp(self):
        self.organization = Organization.objects.create(name='Organization', code='ORG')
        self.member = User.objects.create_user(username='member', organization=self.organization)
        self.client.force_authenticate(self.member)

    def test_acknowledgement_is_idempotent_and_visible_on_detail(self):
        notice = Announcement.objects.create(
            organization=self.organization, created_by=self.member, title='Notice', require_acknowledgement=True,
        )
        url = reverse('announcement-acknowledge', args=[notice.pk])
        first = self.client.post(url)
        self.assertEqual(first.status_code, 200)
        self.assertIsNotNone(first.data['acknowledged_at'])
        self.assertEqual(self.client.post(url).data['acknowledged_at'], first.data['acknowledged_at'])
        self.assertEqual(AnnouncementReadReceipt.objects.count(), 1)
        detail = self.client.get(reverse('announcement-detail', args=[notice.pk]))
        self.assertEqual(detail.data['acknowledged_at'], first.data['acknowledged_at'])

    def test_cannot_acknowledge_unpublished_or_role_restricted_notice(self):
        draft = Announcement.objects.create(organization=self.organization, created_by=self.member, title='Draft', is_published=False)
        restricted = Announcement.objects.create(
            organization=self.organization, created_by=self.member, title='Admins only', target_role=User.Role.ORG_ADMIN,
        )
        for notice in (draft, restricted):
            self.assertEqual(self.client.post(reverse('announcement-acknowledge', args=[notice.pk])).status_code, 404)
        self.assertFalse(AnnouncementReadReceipt.objects.exists())
