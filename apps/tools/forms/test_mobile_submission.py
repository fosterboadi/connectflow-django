from django.test import override_settings
from django.urls import reverse
from rest_framework.test import APITestCase

from apps.accounts.models import User
from apps.organizations.models import Organization
from .models import Form, FormField, FormResponse


@override_settings(SECURE_SSL_REDIRECT=False)
class MobileFormTests(APITestCase):
    def setUp(self):
        org = Organization.objects.create(name='Workspace', code='WORK')
        external = Organization.objects.create(name='Outside workspace', code='OUTSIDE')
        self.owner = User.objects.create_user(username='owner', organization=org)
        self.member = User.objects.create_user(username='member', organization=org)
        self.outside = User.objects.create_user(username='outside', organization=external)
        self.form = Form.objects.create(
            title='Feedback', organization=org, created_by=self.owner, allow_anonymous=True, max_responses=1,
        )
        self.choice = FormField.objects.create(
            form=self.form, label='Needs follow-up?', field_type=FormField.FieldType.DROPDOWN,
            options=['Yes', 'No'], is_required=True,
        )
        self.email = FormField.objects.create(
            form=self.form, label='Email', field_type=FormField.FieldType.EMAIL, is_required=True,
            show_if_field=self.choice, show_if_value='Yes',
        )
        self.submit = reverse('form-submit', args=[self.form.pk])

    def test_validates_visible_answers_and_keeps_anonymous_responses_private(self):
        self.client.force_authenticate(self.outside)
        self.assertEqual(self.client.post(self.submit, {'answers': {str(self.choice.pk): 'No'}}, format='json').status_code, 404)
        self.client.force_authenticate(self.member)
        self.assertEqual(self.client.post(self.submit, {'answers': {str(self.choice.pk): 'Yes'}}, format='json').status_code, 400)
        self.assertEqual(self.client.post(self.submit, {'answers': {
            str(self.choice.pk): 'Yes', str(self.email.pk): 'invalid',
        }}, format='json').status_code, 400)
        accepted = self.client.post(self.submit, {'answers': {str(self.choice.pk): 'No'}}, format='json')
        self.assertEqual(accepted.status_code, 201, accepted.data)
        self.assertIsNone(FormResponse.objects.get(pk=accepted.data['id']).user_id)
        self.assertEqual(self.client.post(self.submit, {'answers': {str(self.choice.pk): 'No'}}, format='json').status_code, 409)

        listing = reverse('form-responses', args=[self.form.pk])
        self.assertEqual(self.client.get(listing).status_code, 403)
        self.client.force_authenticate(self.owner)
        result = self.client.get(listing)
        items = result.data['results'] if isinstance(result.data, dict) else result.data
        self.assertEqual(items[0]['respondent_name'], 'Anonymous')
        self.assertIsNone(items[0]['user_details'])
