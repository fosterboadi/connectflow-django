from uuid import UUID

from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from django.db import transaction
from django.urls import reverse
from rest_framework.exceptions import PermissionDenied, ValidationError
from apps.accounts.models import Notification, User
from rest_framework import viewsets, permissions, filters, serializers
from rest_framework.decorators import action
from rest_framework.response import Response
from .models import (
    Organization, Department, Team, SharedProject, ProjectTask, 
    ProjectMilestone, ProjectFile, ProjectMeeting, ProjectRiskRegister,
    SubscriptionPlan, SubscriptionTransaction, AuditTrail, ControlTest,
    ComplianceRequirement, ComplianceEvidence
)
from .serializers import (
    OrganizationSerializer, DepartmentSerializer, TeamSerializer, SharedProjectSerializer,
    ProjectTaskSerializer, can_edit_project_task, ProjectMilestoneSerializer, ProjectFileSerializer, can_remove_project_file,
    ProjectMeetingSerializer, can_manage_project_meeting, ProjectRiskRegisterSerializer, SubscriptionPlanSerializer,
    SubscriptionTransactionSerializer, AuditTrailSerializer, ControlTestSerializer,
    ComplianceRequirementSerializer, ComplianceEvidenceSerializer
)
from .permissions import HasSubscriptionFeature
from .project_access import can_manage_project_members, remove_project_member, restore_project_member
from .models import ProjectRemoval

class OrganizationViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = OrganizationSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        return Organization.objects.filter(id=self.request.user.organization_id)

class DepartmentViewSet(viewsets.ModelViewSet):
    serializer_class = DepartmentSerializer
    permission_classes = [permissions.IsAuthenticated]

    def _require_admin(self):
        if not (self.request.user.is_admin or self.request.user.role == 'SUPER_ADMIN'):
            raise permissions.PermissionDenied('Only organization administrators can manage departments.')

    def get_queryset(self):
        return Department.objects.filter(organization=self.request.user.organization)

    def perform_create(self, serializer):
        self._require_admin()
        serializer.save(organization=self.request.user.organization)

    def perform_update(self, serializer):
        self._require_admin()
        serializer.save()

    def perform_destroy(self, instance):
        self._require_admin()
        instance.delete()

class TeamViewSet(viewsets.ModelViewSet):
    serializer_class = TeamSerializer
    permission_classes = [permissions.IsAuthenticated]

    def _require_admin(self):
        if not (self.request.user.is_admin or self.request.user.role == 'SUPER_ADMIN'):
            raise permissions.PermissionDenied('Only organization administrators can manage teams.')

    def get_queryset(self):
        return Team.objects.filter(department__organization=self.request.user.organization)

    def perform_create(self, serializer):
        self._require_admin()
        serializer.save()

    def perform_update(self, serializer):
        self._require_admin()
        serializer.save()

    def perform_destroy(self, instance):
        self._require_admin()
        instance.delete()

class SharedProjectViewSet(viewsets.ModelViewSet):
    serializer_class = SharedProjectSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        user = self.request.user
        return SharedProject.objects.filter(members=user)

    @action(detail=False, methods=['post'], url_path='join')
    @transaction.atomic
    def join(self, request):
        field = serializers.CharField(max_length=50)
        code = field.run_validation(request.data.get('access_code'))
        user = User.objects.select_for_update().get(pk=request.user.pk)
        if not user.organization_id or not user.organization.is_active:
            raise PermissionDenied('Join an active organization before joining a project.')
        if not user.email_verified:
            raise PermissionDenied('Verify your email before joining a project.')

        project = SharedProject.objects.select_for_update().filter(access_code=code).first()
        if project is None:
            raise ValidationError({'access_code': 'Invalid project code.'})
        if ProjectRemoval.objects.filter(project=project, user=user).exists():
            raise PermissionDenied('A project manager must restore your access before you can rejoin.')
        organization_id = user.organization_id
        if project.host_organization_id != organization_id and not project.guest_organizations.filter(pk=organization_id).exists():
            if not user.is_admin:
                raise PermissionDenied('An organization administrator must join this project first.')
            project.guest_organizations.add(organization_id)
        project.members.add(user)
        return Response(self.get_serializer(project).data)

    def perform_create(self, serializer):
        serializer.save(created_by=self.request.user, host_organization=self.request.user.organization)

    def perform_update(self, serializer):
        if (
            serializer.instance.created_by_id != self.request.user.id
            and serializer.instance.host_organization_id != self.request.user.organization_id
        ):
            raise permissions.PermissionDenied(
                'Only the project creator or host organization can edit this project.'
            )
        serializer.save()

    def perform_destroy(self, instance):
        if (
            instance.created_by_id != self.request.user.id
            and instance.host_organization_id != self.request.user.organization_id
        ):
            raise permissions.PermissionDenied(
                'Only the project creator or host organization can delete this project.'
            )
        instance.delete()

    @action(detail=True, methods=['get'], url_path='members')
    def members(self, request, pk=None):
        project = self.get_object()
        return Response([
            {'id': member.pk, 'username': member.username, 'full_name': member.get_full_name()}
            for member in project.members.filter(is_active=True).order_by('first_name', 'last_name', 'username')
        ])

    @action(detail=True, methods=['get'], url_path='membership')
    def membership(self, request, pk=None):
        project = self.get_object()
        can_manage = can_manage_project_members(request.user, project)
        members = [{
            'id': member.pk, 'username': member.username, 'full_name': member.get_full_name(),
            'can_remove': can_manage and member.pk not in (request.user.pk, project.created_by_id)
            and not member.is_superuser and member.role != User.Role.SUPER_ADMIN,
        } for member in project.members.filter(is_active=True).order_by('username')]
        removed = [{
            'id': entry.user_id, 'username': entry.user.username, 'full_name': entry.user.get_full_name(),
        } for entry in ProjectRemoval.objects.filter(project=project).select_related('user')] if can_manage else []
        return Response({'members': members, 'removed': removed})

    @action(detail=True, methods=['post'], url_path='change-membership')
    def change_membership(self, request, pk=None):
        project = self.get_object()
        member_id = serializers.IntegerField(min_value=1, max_value=9223372036854775807).run_validation(request.data.get('member_id'))
        decision = serializers.ChoiceField(choices=['remove', 'restore']).run_validation(request.data.get('decision'))
        operation = remove_project_member if decision == 'remove' else restore_project_member
        try:
            operation(request.user, project.pk, member_id)
        except PermissionError as error:
            raise PermissionDenied(str(error))
        return Response({'detail': 'Project membership updated.'})

    @action(detail=True, methods=['get'], permission_classes=[permissions.IsAuthenticated, HasSubscriptionFeature('has_analytics')])
    def analytics(self, request, pk=None):
        project = self.get_object()
        # Scale-Ready: Return basic stats for the API
        data = {
            'member_count': project.members.count(),
            'channel_count': project.channels.count(),
            'file_count': project.files.count(),
            'task_count': project.tasks.count(),
        }
        return Response(data)

class ProjectTaskViewSet(viewsets.ModelViewSet):
    serializer_class = ProjectTaskSerializer
    permission_classes = [permissions.IsAuthenticated]
    filter_backends = [filters.SearchFilter]
    search_fields = ['title', 'description']

    def get_queryset(self):
        return ProjectTask.objects.filter(project__members=self.request.user).select_related('project', 'creator', 'assigned_to')

    def filter_queryset(self, queryset):
        project = self.request.query_params.get('project') if self.action == 'list' else None
        if project is not None:
            try:
                project_id = UUID(project)
            except ValueError:
                raise ValidationError({'project': 'Select a valid project.'})
            queryset = queryset.filter(project_id=project_id)
        return super().filter_queryset(queryset)

    def perform_update(self, serializer):
        task = serializer.instance
        if not can_edit_project_task(self.request.user, task):
            raise PermissionDenied('You do not have permission to change this task.')
        serializer.save()

    def perform_create(self, serializer):
        serializer.save(creator=self.request.user)

class ProjectMilestoneViewSet(viewsets.ModelViewSet):
    serializer_class = ProjectMilestoneSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        return ProjectMilestone.objects.filter(project__members=self.request.user)

class ProjectFileViewSet(viewsets.ModelViewSet):
    serializer_class = ProjectFileSerializer
    permission_classes = [permissions.IsAuthenticated]

    http_method_names = ['get', 'post', 'delete', 'head', 'options']

    def get_queryset(self):
        files = ProjectFile.objects.filter(project__members=self.request.user).select_related('project', 'uploader')
        project = self.request.query_params.get('project') if self.action == 'list' else None
        if project is not None:
            try:
                files = files.filter(project_id=UUID(project))
            except ValueError:
                raise ValidationError({'project': 'Select a valid project.'})
        return files

    @transaction.atomic
    def perform_create(self, serializer):
        project = serializer.validated_data['project']
        organization = Organization.objects.select_for_update().get(pk=project.host_organization_id)
        limit = organization.get_plan().max_storage_mb
        file_size_mb = serializer.validated_data['file'].size / (1024 * 1024)
        if limit >= 0 and organization.get_storage_usage() + file_size_mb > limit:
            raise ValidationError({'file': 'This upload exceeds the organization’s available storage.'})
        serializer.save(uploader=self.request.user)

    def perform_destroy(self, instance):
        if not can_remove_project_file(self.request.user, instance):
            raise PermissionDenied('You do not have permission to remove this file.')
        instance.delete()


class ProjectMeetingViewSet(viewsets.ModelViewSet):
    serializer_class = ProjectMeetingSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        meetings = ProjectMeeting.objects.filter(project__members=self.request.user).select_related('project', 'organizer')
        project = self.request.query_params.get('project') if self.action == 'list' else None
        if project is not None:
            try:
                meetings = meetings.filter(project_id=UUID(project))
            except ValueError:
                raise ValidationError({'project': 'Select a valid project.'})
        return meetings

    def perform_create(self, serializer):
        self._notify_members(serializer.save(organizer=self.request.user), 'Meeting scheduled')

    def perform_update(self, serializer):
        if not can_manage_project_meeting(self.request.user, serializer.instance):
            raise PermissionDenied('You do not have permission to edit this meeting.')
        self._notify_members(serializer.save(), 'Meeting updated')

    def perform_destroy(self, instance):
        if not can_manage_project_meeting(self.request.user, instance):
            raise PermissionDenied('You do not have permission to delete this meeting.')
        instance.delete()

    def _notify_members(self, meeting, action_label):
        sender = self.request.user
        link = reverse('organizations:project_meetings', kwargs={'pk': meeting.project_id})

        def deliver():
            layer = get_channel_layer()
            for member in meeting.project.members.filter(is_active=True).exclude(pk=sender.pk):
                notice = Notification.notify(
                    recipient=member, sender=sender, notification_type='PROJECT',
                    title=f'{action_label}: {meeting.title}',
                    content=f'{action_label} in {meeting.project.name}.', link=link,
                )
                if layer:
                    async_to_sync(layer.group_send)(f'notifications_{member.pk}', {
                        'type': 'send_notification', 'id': str(notice.pk),
                        'title': notice.title, 'content': notice.content,
                        'notification_type': notice.notification_type, 'link': link,
                    })

        transaction.on_commit(deliver, robust=True)


class ProjectRiskRegisterViewSet(viewsets.ModelViewSet):
    serializer_class = ProjectRiskRegisterSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        return ProjectRiskRegister.objects.filter(project__members=self.request.user)

class SubscriptionPlanViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = SubscriptionPlan.objects.all()
    serializer_class = SubscriptionPlanSerializer
    permission_classes = [permissions.IsAuthenticated]

class SubscriptionTransactionViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = SubscriptionTransactionSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        return SubscriptionTransaction.objects.filter(organization=self.request.user.organization)

class AuditTrailViewSet(viewsets.ModelViewSet):
    serializer_class = AuditTrailSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        return AuditTrail.objects.filter(project__members=self.request.user)

class ControlTestViewSet(viewsets.ModelViewSet):
    serializer_class = ControlTestSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        return ControlTest.objects.filter(project__members=self.request.user)

class ComplianceRequirementViewSet(viewsets.ModelViewSet):
    serializer_class = ComplianceRequirementSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        return ComplianceRequirement.objects.filter(project__members=self.request.user)

class ComplianceEvidenceViewSet(viewsets.ModelViewSet):
    serializer_class = ComplianceEvidenceSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        return ComplianceEvidence.objects.filter(requirement__project__members=self.request.user)
