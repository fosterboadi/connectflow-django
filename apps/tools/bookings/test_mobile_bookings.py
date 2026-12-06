from django.test import override_settings
from django.urls import reverse
from rest_framework.test import APITestCase

from apps.accounts.models import User
from apps.organizations.models import Organization
from .models import Booking, Resource


@override_settings(SECURE_SSL_REDIRECT=False)
class MobileBookingTests(APITestCase):
    def setUp(self):
        org = Organization.objects.create(name='Workspace', code='WORK')
        self.member = User.objects.create_user(username='member', organization=org)
        self.admin = User.objects.create_user(username='admin', organization=org, role=User.Role.ORG_ADMIN)
        self.resource = Resource.objects.create(name='Room', organization=org, requires_approval=True)
        self.client.force_authenticate(self.member)
        self.input = {'resource': self.resource.pk, 'title': 'Planning',
                      'start_time': '2027-01-10T10:00:00Z', 'end_time': '2027-01-10T11:00:00Z'}

    def test_approve_cancel_and_reserve_same_slot_again(self):
        url = reverse('booking-list')
        first = self.client.post(url, self.input)
        self.assertEqual(first.status_code, 201, first.data)
        self.assertEqual(first.data['status'], Booking.Status.PENDING)
        self.assertEqual(self.client.post(url, self.input).status_code, 400)
        pk = first.data['id']
        review = reverse('booking-review', args=[pk])
        self.assertEqual(self.client.post(review, {'decision': 'approve'}).status_code, 403)
        self.client.force_authenticate(self.admin)
        for _ in range(2):
            self.assertEqual(self.client.post(review, {'decision': 'approve'}).data['status'], Booking.Status.CONFIRMED)
        self.client.force_authenticate(self.member)
        self.assertEqual(self.client.patch(reverse('booking-detail', args=[pk]), {'title': 'Late change'}).status_code, 403)
        self.assertEqual(self.client.post(reverse('booking-cancel', args=[pk])).data['status'], Booking.Status.CANCELLED)
        self.assertEqual(self.client.post(url, self.input).status_code, 201)

    def test_auto_confirmation_and_invalid_range(self):
        self.resource.requires_approval = False
        self.resource.save(update_fields=['requires_approval'])
        url = reverse('booking-list')
        self.assertEqual(self.client.post(url, {**self.input, 'end_time': self.input['start_time']}).status_code, 400)
        self.assertEqual(self.client.post(url, self.input).data['status'], Booking.Status.CONFIRMED)
