from datetime import date, timedelta

from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APITestCase

from apps.accounts.models import User
from apps.organizations.models import Organization
from .models import PerformanceReview, Responsibility


@override_settings(SECURE_SSL_REDIRECT=False)
class MobilePerformanceTests(APITestCase):
    def setUp(self):
        org = Organization.objects.create(name='Workspace', code='WORK')
        self.reviewer = User.objects.create_user(username='reviewer', organization=org, role=User.Role.ORG_ADMIN)
        self.member = User.objects.create_user(username='member', organization=org)
        self.peer = User.objects.create_user(username='peer', organization=org)
        self.review = PerformanceReview.objects.create(
            organization=org, user=self.member, reviewer=self.reviewer,
            review_period_start=date(2026, 11, 1), review_period_end=date(2026, 11, 30),
        )
        self.item = Responsibility.objects.create(
            organization=org, title='Reconcile accounts', user=self.member,
            assigned_by=self.reviewer, deadline=timezone.now() + timedelta(days=3),
        )

    def test_review_access_and_finalization(self):
        url = reverse('performance-review-finalize', args=[self.review.pk])
        self.client.force_authenticate(self.peer)
        self.assertEqual(self.client.post(url).status_code, 404)
        self.client.force_authenticate(self.member)
        self.assertEqual(self.client.post(url).status_code, 403)
        self.assertEqual(self.client.get(reverse('performance-audit-log-list')).status_code, 403)
        self.client.force_authenticate(self.reviewer)
        result = self.client.post(url)
        self.assertEqual(result.status_code, 200, result.data)
        self.assertEqual(result.data['status'], 'FINALIZED')
        self.assertFalse(result.data['can_finalize'])

    def test_responsibility_can_be_completed_idempotently_by_assignee(self):
        url = reverse('responsibility-complete', args=[self.item.pk])
        self.client.force_authenticate(self.peer)
        self.assertEqual(self.client.post(url).status_code, 404)
        self.client.force_authenticate(self.member)
        result = self.client.post(url)
        self.assertEqual(result.status_code, 200, result.data)
        self.assertFalse(result.data['can_complete'])
        self.assertEqual(result.data['completed_at'], self.client.post(url).data['completed_at'])
        self.item.refresh_from_db()
        self.assertEqual(self.item.completed_by, self.member)

    def test_authoring_assignments_reviews_and_score_override(self):
        metric_url = reverse('kpi-metric-author')
        self.client.force_authenticate(self.member)
        self.assertEqual(self.client.post(metric_url, {'name': 'Volume'}, format='json').status_code, 403)
        self.client.force_authenticate(self.reviewer)
        metric = self.client.post(metric_url, {'name': 'Volume', 'metric_type': 'NUMERIC'}, format='json')
        self.assertEqual(metric.status_code, 201, metric.data)
        assignment = {'user': self.member.pk, 'metric': metric.data['id'], 'review_period': '2026-11'}
        assignment_url = reverse('kpi-assignment-assign')
        self.assertEqual(self.client.post(assignment_url, assignment, format='json').status_code, 201)
        self.assertEqual(self.client.post(assignment_url, assignment, format='json').status_code, 200)
        review = self.client.post(reverse('performance-review-author'), {
            'user': self.member.pk, 'review_period_start': '2026-11-01', 'review_period_end': '2026-11-30',
        }, format='json')
        self.assertEqual(review.status_code, 201, review.data)
        self.assertEqual(len(review.data['scores']), 1)
        override_url = reverse('performance-review-override-score', args=[review.data['id']])
        override = {'score_id': review.data['scores'][0]['id'], 'score': '75', 'reason': 'Verified against records'}
        updated = self.client.post(override_url, override, format='json')
        self.assertEqual(updated.status_code, 200, updated.data)
        self.assertEqual(updated.data['scores'][0]['effective_score'], '75.00')
