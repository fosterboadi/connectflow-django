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

    def test_only_owner_adds_fields_and_reorders_them(self):
        create = reverse('form-field-list')
        payload = {'form': self.form.pk, 'label': 'Notes', 'field_type': 'SHORT_TEXT'}
        self.client.force_authenticate(self.member)
        self.assertEqual(self.client.post(create, payload).status_code, 403)
        self.client.force_authenticate(self.owner)
        created = self.client.post(create, payload)
        self.assertEqual(created.status_code, 201, created.data)
        created_id = created.data['id']
        invalid = self.client.patch(reverse('form-field-detail', args=[created_id]), {'show_if_field': created_id})
        self.assertEqual(invalid.status_code, 400)
        order = reverse('form-field-order', args=[self.form.pk])
        self.assertEqual(self.client.put(order, {'field_ids': [created_id]}, format='json').status_code, 400)
        ordered = self.client.put(order, {'field_ids': [created_id, str(self.choice.pk), str(self.email.pk)]}, format='json')
        self.assertEqual(ordered.status_code, 200, ordered.data)
        self.assertEqual([item['id'] for item in ordered.data['fields']], [created_id, str(self.choice.pk), str(self.email.pk)])
