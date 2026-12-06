from django.test import override_settings
from django.urls import reverse
from rest_framework.test import APITestCase

from apps.accounts.models import User
from apps.organizations.models import Organization, SubscriptionPlan, SubscriptionTransaction


@override_settings(SECURE_SSL_REDIRECT=False)
class MobileAdministrationTests(APITestCase):
    def setUp(self):
        self.plan = SubscriptionPlan.objects.create(name='Starter', price_monthly=10)
        self.org = Organization.objects.create(name='Workspace', code='WORK', subscription_plan=self.plan)
        self.member = User.objects.create_user(username='member', organization=self.org)
        self.admin = User.objects.create_user(username='admin', organization=self.org, role=User.Role.ORG_ADMIN)

    def test_billing_is_admin_only_and_scoped_to_organization(self):
        other = Organization.objects.create(name='Other', code='OTHER')
        SubscriptionTransaction.objects.create(organization=other, amount=50, reference='other')
        SubscriptionTransaction.objects.create(organization=self.org, amount=10, reference='mine')
        SubscriptionPlan.objects.create(name='Hidden', is_active=False)
        url = reverse('mobile-billing')
        self.assertEqual(self.client.get(url).status_code, 401)
        self.client.force_authenticate(self.member)
        self.assertEqual(self.client.get(url).status_code, 403)
        self.client.force_authenticate(self.admin)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['current_plan'], 'Starter')
        self.assertEqual([plan['name'] for plan in response.data['plans']], ['Starter'])
        self.assertEqual(len(response.data['payments']), 1)
        self.assertEqual(response.data['payments'][0]['amount'], 10)

    def test_platform_access_matches_the_existing_web_gate(self):
        self.client.force_authenticate(self.admin)
        endpoint = reverse('mobile-platform')
        self.assertEqual(self.client.get(endpoint).status_code, 403)
        staff = User.objects.create_user(username='staff', role=User.Role.SUPER_ADMIN, is_staff=False)
        self.client.force_authenticate(staff)
        self.assertEqual(self.client.get(endpoint).status_code, 403)
        staff.is_staff = True
        staff.save(update_fields=['is_staff'])
        self.assertTrue(self.client.get(reverse('mobile-administration-access')).data['platform'])
        response = self.client.get(endpoint)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['organizations'], 1)
        self.assertIn(reverse('support:platform_ticket_list'), [link['path'] for link in response.data['links']])
