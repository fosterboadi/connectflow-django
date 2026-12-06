from django.utils import timezone
from rest_framework import serializers
from .models import (
    Organization, Department, Team, SharedProject, ProjectTask, 
    ProjectMilestone, ProjectFile, ProjectMeeting, ProjectRiskRegister,
    SubscriptionPlan, SubscriptionTransaction, AuditTrail, ControlTest,
    ComplianceRequirement, ComplianceEvidence
)
from apps.accounts.serializers import UserSerializer

def _request_user(serializer):
    request = serializer.context.get('request')
    return request.user if request and request.user.is_authenticated else None

def _validate_project_access(serializer, project):
    user = _request_user(serializer)
    if user and not project.members.filter(pk=user.pk).exists():
        raise serializers.ValidationError(
            {'project': 'You do not have access to this project.'}
        )

class OrganizationSerializer(serializers.ModelSerializer):
    class Meta:
        model = Organization
        fields = ['id', 'name', 'code', 'logo', 'description', 'timezone', 'industry', 'website', 'size', 'headquarters']

class DepartmentSerializer(serializers.ModelSerializer):
    head_details = UserSerializer(source='head', read_only=True)
    
    class Meta:
        model = Department
        fields = ['id', 'name', 'description', 'head', 'head_details', 'is_active', 'member_count']

class TeamSerializer(serializers.ModelSerializer):
    manager_details = UserSerializer(source='manager', read_only=True)
    department_name = serializers.ReadOnlyField(source='department.name')

    class Meta:
        model = Team
        fields = ['id', 'name', 'description', 'department', 'department_name', 'manager', 'manager_details', 'member_count', 'is_active']

    def validate_department(self, department):
        user = _request_user(self)
        if user and department.organization_id != user.organization_id:
            raise serializers.ValidationError(
                'You cannot use a department from another organization.'
            )
        return department

class ProjectMilestoneSerializer(serializers.ModelSerializer):
    class Meta:
        model = ProjectMilestone
        fields = ['id', 'project', 'title', 'description', 'target_date', 'is_completed', 'completed_at']
        read_only_fields = ['completed_at']

    def create(self, validated_data):
        if validated_data.get('is_completed'):
            validated_data['completed_at'] = timezone.now()
        return super().create(validated_data)

    def update(self, instance, validated_data):
        completed = validated_data.get('is_completed', instance.is_completed)
        if completed != instance.is_completed:
            validated_data['completed_at'] = timezone.now() if completed else None
        return super().update(instance, validated_data)


    def validate_project(self, project):
        _validate_project_access(self, project)
        return project

def can_edit_project_task(user, task):
    return (
        user.is_admin or user.is_manager
        or user.pk in (task.project.created_by_id, task.creator_id, task.assigned_to_id)
    )


class ProjectTaskSerializer(serializers.ModelSerializer):
    can_edit = serializers.SerializerMethodField()
    creator_details = UserSerializer(source='creator', read_only=True)
    assigned_to_details = UserSerializer(source='assigned_to', read_only=True)

    class Meta:
        model = ProjectTask
        fields = ['id', 'project', 'creator', 'creator_details', 'assigned_to', 'assigned_to_details', 'title', 'description', 'status', 'due_date', 'created_at', 'can_edit']
        read_only_fields = ['creator']

    def get_can_edit(self, task):
        user = _request_user(self)
        return bool(user and can_edit_project_task(user, task))

    def validate(self, attrs):
        project = attrs.get('project', self.instance.project if self.instance else None)
        assignee = attrs.get('assigned_to', self.instance.assigned_to if self.instance else None)
        if project and assignee and not project.members.filter(pk=assignee.pk).exists():
            raise serializers.ValidationError({'assigned_to': 'Choose a member of this project.'})
        return attrs

    def validate_project(self, project):
        _validate_project_access(self, project)
        return project

def can_remove_project_file(user, project_file):
    return (
        user.is_admin or user.is_manager
        or user.pk in (project_file.uploader_id, project_file.project.created_by_id)
    )


class ProjectFileSerializer(serializers.ModelSerializer):
    file = serializers.FileField(write_only=True)
    can_remove = serializers.SerializerMethodField()
    uploader_details = UserSerializer(source='uploader', read_only=True)
    file_url = serializers.SerializerMethodField()

    class Meta:
        model = ProjectFile
        fields = ['id', 'project', 'uploader', 'uploader_details', 'file', 'file_url', 'name', 'description', 'created_at', 'can_remove']
        read_only_fields = ['uploader']

    def get_can_remove(self, project_file):
        user = _request_user(self)
        return bool(user and can_remove_project_file(user, project_file))

    def validate_project(self, project):
        _validate_project_access(self, project)
        return project

    def get_file_url(self, obj):
        return obj.file.build_url(secure=True) if obj.file else None

def can_manage_project_meeting(user, meeting):
    return (
        user.is_admin or user.is_manager
        or user.pk in (meeting.organizer_id, meeting.project.created_by_id)
    )


class ProjectMeetingSerializer(serializers.ModelSerializer):
    can_manage = serializers.SerializerMethodField()
    organizer_details = UserSerializer(source='organizer', read_only=True)

    class Meta:
        model = ProjectMeeting
        fields = ['id', 'project', 'organizer', 'organizer_details', 'title', 'description', 'start_time', 'end_time', 'meeting_link', 'can_manage']
        read_only_fields = ['organizer']

    def get_can_manage(self, meeting):
        user = _request_user(self)
        return bool(user and can_manage_project_meeting(user, meeting))

    def validate(self, attrs):
        start = attrs.get('start_time', self.instance.start_time if self.instance else None)
        end = attrs.get('end_time', self.instance.end_time if self.instance else None)
        if start and end and end <= start:
            raise serializers.ValidationError({'end_time': 'The end time must be after the start time.'})
        link = attrs.get('meeting_link')
        if link and not link.lower().startswith(('https://', 'http://')):
            raise serializers.ValidationError({'meeting_link': 'Enter an HTTP or HTTPS meeting link.'})
        return attrs

    def validate_project(self, project):
        if self.instance and project.pk != self.instance.project_id:
            raise serializers.ValidationError('A meeting cannot be moved to another project.')
        _validate_project_access(self, project)
        return project

class ProjectRiskRegisterSerializer(serializers.ModelSerializer):
    owner_details = UserSerializer(source='owner', read_only=True)

    class Meta:
        model = ProjectRiskRegister
        fields = ['id', 'project', 'category', 'description', 'probability', 'impact', 'mitigation_plan', 'owner', 'owner_details', 'status']

    def validate_project(self, project):
        _validate_project_access(self, project)
        return project

class SharedProjectSerializer(serializers.ModelSerializer):
    host_organization_name = serializers.ReadOnlyField(source='host_organization.name')
    creator_details = UserSerializer(source='created_by', read_only=True)
    milestones = ProjectMilestoneSerializer(many=True, read_only=True)

    class Meta:
        model = SharedProject
        fields = [
            'id', 'name', 'description', 'host_organization', 'host_organization_name', 
            'created_by', 'creator_details', 'access_code', 'created_at', 'milestones'
        ]
        read_only_fields = ['access_code', 'created_at', 'host_organization', 'created_by']

    def validate(self, data):
        """
        Scale Check: Ensure host organization isn't exceeding their project limit.
        """
        request = self.context.get('request')
        if request and request.method == 'POST':
            host_org = request.user.organization if request.user else None
            
            if host_org and not host_org.can_create_project():
                plan = host_org.get_plan()
                raise serializers.ValidationError(
                    f"Organization '{host_org.name}' has reached the limit of {plan.max_projects} project(s) for the '{plan.name}' plan."
                )
        return data

class SubscriptionPlanSerializer(serializers.ModelSerializer):
    class Meta:
        model = SubscriptionPlan
        fields = '__all__'

class SubscriptionTransactionSerializer(serializers.ModelSerializer):
    class Meta:
        model = SubscriptionTransaction
        fields = '__all__'

class AuditTrailSerializer(serializers.ModelSerializer):
    auditor_details = UserSerializer(source='auditor', read_only=True)

    class Meta:
        model = AuditTrail
        fields = '__all__'
        read_only_fields = ('auditor',)

class ControlTestSerializer(serializers.ModelSerializer):
    tester_details = UserSerializer(source='tester', read_only=True)

    class Meta:
        model = ControlTest
        fields = '__all__'
        read_only_fields = ('tester',)

    def validate(self, data):
        sample_size = data.get('sample_size', getattr(self.instance, 'sample_size', 0))
        exceptions = data.get('exceptions_found', getattr(self.instance, 'exceptions_found', 0))
        if sample_size < 0 or not 0 <= exceptions <= sample_size:
            raise serializers.ValidationError('Enter a nonnegative sample size and an exception count within that sample.')
        return data


class ComplianceRequirementSerializer(serializers.ModelSerializer):
    class Meta:
        model = ComplianceRequirement
        fields = '__all__'

class ComplianceEvidenceSerializer(serializers.ModelSerializer):
    can_remove = serializers.SerializerMethodField()
    upload = serializers.FileField(source='document', write_only=True, required=False)
    file_url = serializers.SerializerMethodField()

    class Meta:
        model = ComplianceEvidence
        fields = '__all__'
        read_only_fields = ('uploaded_by', 'document')

    def get_can_remove(self, obj):
        user = _request_user(self)
        return bool(user and (user.is_admin or obj.uploaded_by_id == user.pk))

    def get_file_url(self, obj):
        return obj.document.url if obj.document else None
