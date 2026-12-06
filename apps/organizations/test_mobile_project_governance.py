from unittest.mock import patch

from cloudinary import CloudinaryResource
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.urls import reverse
from rest_framework.test import APITestCase

from apps.accounts.models import User
from .models import AuditTrail, ComplianceEvidence, ComplianceRequirement, Organization, ProjectTask, SharedProject, SubscriptionPlan


@override_settings(SECURE_SSL_REDIRECT=False)
class ProjectGovernanceTests(APITestCase):
    def setUp(self):
        plan = SubscriptionPlan.objects.create(name='Governance', has_governance_suite=True, has_analytics=True)
        host = Organization.objects.create(name='Host', code='HOST', subscription_plan=plan)
        guest = Organization.objects.create(name='Guest', code='GUEST')
        self.admin = User.objects.create_user(username='admin', organization=host, role=User.Role.ORG_ADMIN)
        self.member = User.objects.create_user(username='guest', organization=guest)
        self.outsider = User.objects.create_user(username='outsider', organization=host)
        self.project = SharedProject.objects.create(name='Project', host_organization=host, created_by=self.admin)
        self.project.guest_organizations.add(guest)
        self.project.members.add(self.admin, self.member)
        self.unlicensed = SharedProject.objects.create(name='Unlicensed', host_organization=guest, created_by=self.member)
        self.unlicensed.members.add(self.member)
        self.client.force_authenticate(self.member)

    def test_analytics_uses_host_plan_and_project_membership(self):
        ProjectTask.objects.create(project=self.project, creator=self.admin, assigned_to=self.member, title='Done', status='COMPLETED')
        path = reverse('project-analytics', args=[self.project.pk])
        response = self.client.get(path)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['task_statuses'], [{'status': 'COMPLETED', 'count': 1}])
        self.assertEqual(response.data['contributors'][0]['completed_tasks'], 1)
        self.assertEqual(self.client.get(reverse('project-analytics', args=[self.unlicensed.pk])).status_code, 403)
        self.client.force_authenticate(self.outsider)
        self.assertEqual(self.client.get(path).status_code, 404)

    def test_audit_creation_records_current_user_and_applies_plan(self):
        path = reverse('audit-trail-list')
        payload = {
            'project': self.project.pk, 'audit_type': 'PROJ', 'audit_date': '2026-12-06',
            'findings': ['Open item'], 'recommendations': 'Review', 'risk_rating': 'LOW',
            'auditor': self.outsider.pk,
        }
        response = self.client.post(path, payload, format='json')
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(AuditTrail.objects.get().auditor, self.member)
        self.assertEqual(self.client.post(path, {**payload, 'project': self.unlicensed.pk}, format='json').status_code, 403)
        self.client.force_authenticate(self.outsider)
        self.assertEqual(self.client.get(path, {'project': self.project.pk}).status_code, 404)
        self.assertEqual(self.client.post(path, payload, format='json').status_code, 403)

    def test_evidence_review_requires_compliance_permissions(self):
        requirement = ComplianceRequirement.objects.create(
            project=self.project, regulation='SOX', requirement_id='R-1', requirement_text='Keep evidence',
        )
        ComplianceRequirement.objects.create(
            project=self.project, regulation='SOX', requirement_id='R-2', requirement_text='Out of scope', applicable=False,
        )
        with patch('cloudinary.uploader.upload_resource', return_value=CloudinaryResource(public_id='audit', format='pdf')):
            created = self.client.post(reverse('compliance-evidence-list'), {
                'requirement': requirement.pk, 'evidence_type': 'Report', 'validity_period': '2027-01-01',
                'review_status': 'APPROVED', 'uploaded_by': self.outsider.pk,
                'upload': SimpleUploadedFile('report.pdf', b'report'),
            }, format='multipart')
        self.assertEqual(created.status_code, 201, created.data)
        evidence = ComplianceEvidence.objects.get()
        self.assertEqual(evidence.uploaded_by, self.member)
        self.assertEqual(evidence.review_status, 'PENDING')
        detail = reverse('compliance-evidence-detail', args=[evidence.pk])
        self.assertEqual(self.client.patch(detail, {'review_status': 'APPROVED'}, format='json').status_code, 403)
        self.client.force_authenticate(self.admin)
        self.assertEqual(self.client.patch(detail, {'review_status': 'APPROVED'}, format='json').status_code, 200)
        summary = self.client.get(reverse('project-governance', args=[self.project.pk]))
        self.assertEqual(summary.data['applicable_requirements'], 1)
        self.assertEqual(summary.data['covered_requirements'], 1)

    def test_controls_validate_counts_and_requirements_require_role(self):
        controls = reverse('control-test-list')
        data = {
            'project': self.project.pk, 'control_objective': 'Reconcile',
            'test_procedure': 'Inspect sample', 'sample_size': 4, 'exceptions_found': 5,
            'test_result': 'PASS',
        }
        self.assertEqual(self.client.post(controls, data, format='json').status_code, 400)
        created = self.client.post(controls, {**data, 'exceptions_found': 0}, format='json')
        self.assertEqual(created.status_code, 201, created.data)
        self.assertEqual(created.data['tester'], self.member.pk)
        requirements = reverse('compliance-requirement-list')
        payload = {
            'project': self.project.pk, 'regulation': 'SOX', 'requirement_id': 'R-5',
            'requirement_text': 'Retain evidence',
        }
        self.assertEqual(self.client.post(requirements, payload, format='json').status_code, 403)
        self.client.force_authenticate(self.admin)
        self.assertEqual(self.client.post(requirements, payload, format='json').status_code, 201)
        self.assertEqual(self.client.get(reverse('project-governance', args=[self.project.pk])).data['passed_controls'], 1)
