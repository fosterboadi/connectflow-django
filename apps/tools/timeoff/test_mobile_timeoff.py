from datetime import timedelta

from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APITestCase

from apps.accounts.models import User
from apps.organizations.models import Organization
from .models import LeaveBalance, LeaveRequest, LeaveType


@override_settings(SECURE_SSL_REDIRECT=False)
class MobileTimeOffTests(APITestCase):
    def setUp(self):
        org = Organization.objects.create(name='Team workspace', code='TEAM')
        self.member = User.objects.create_user(username='member', organization=org)
        self.manager = User.objects.create_user(username='manager', organization=org, role=User.Role.TEAM_MANAGER)
        self.leave_type = LeaveType.objects.create(name='Annual leave', organization=org, counts_as_leave=True)
        self.start = timezone.now().date() + timedelta(days=2)
        self.balance = LeaveBalance.objects.create(user=self.member, leave_type=self.leave_type, year=self.start.year, total_allocated=10)
        self.client.force_authenticate(self.member)

    def create_request(self, days=2):
        return self.client.post(reverse('leave-request-list'), {
            'leave_type': self.leave_type.pk,
            'start_date': self.start,
            'end_date': self.start + timedelta(days=days - 1),
        })

    def test_review_deducts_once_and_locks_request(self):
        created = self.create_request()
        self.assertEqual(created.status_code, 201, created.data)
        leave = LeaveRequest.objects.get(pk=created.data['id'])
        self.assertEqual(leave.total_days, 2)
        review = reverse('leave-request-review', args=[leave.pk])
        self.assertEqual(self.client.post(review, {'decision': 'approve'}).status_code, 403)
        self.client.force_authenticate(self.manager)
        for _ in range(2):
            self.assertEqual(self.client.post(review, {'decision': 'approve'}).status_code, 200)
        self.assertEqual(self.client.post(review, {'decision': 'reject'}).status_code, 409)
        self.balance.refresh_from_db()
        self.assertEqual(self.balance.used, 2)
        self.client.force_authenticate(self.member)
        self.assertEqual(self.client.patch(reverse('leave-request-detail', args=[leave.pk]), {'reason': 'late edit'}).status_code, 403)

    def test_validation_edit_and_withdraw(self):
        self.assertEqual(self.create_request(days=11).status_code, 400)
        created = self.create_request()
        leave_id = created.data['id']
        edited = self.client.patch(reverse('leave-request-detail', args=[leave_id]), {'end_date': self.start})
        self.assertEqual(edited.status_code, 200)
        self.assertEqual(LeaveRequest.objects.get(pk=leave_id).total_days, 1)
        cancel = reverse('leave-request-cancel', args=[leave_id])
        for _ in range(2):
            self.assertEqual(self.client.post(cancel).data['status'], 'CANCELLED')
