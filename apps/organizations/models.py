from django.conf import settings
from django.db import models
from django.utils.translation import gettext_lazy as _
import uuid
from cloudinary.models import CloudinaryField


class SubscriptionPlan(models.Model):
    """
    Defines tiers and their benefits.
    Managed by Super Admins via the Platform suite.
    """
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=100, unique=True)
    price_monthly = models.DecimalField(max_digits=10, decimal_places=2, default=0.00)
    
    # Provider IDs (Link to external products)
    paystack_plan_code = models.CharField(max_length=255, blank=True, null=True, help_text=_("Paystack Plan Code (e.g., PLN_...)"))

    # Quantitative Limits
    max_users = models.IntegerField(default=10, help_text=_("Maximum users allowed in the organization"))
    max_projects = models.IntegerField(default=1, help_text=_("Maximum shared projects allowed"))
    max_storage_mb = models.IntegerField(default=500, help_text=_("Storage limit in MB"))
    
    # Feature Toggles
    has_analytics = models.BooleanField(default=False)
    has_governance_suite = models.BooleanField(default=False, help_text=_("Access to Risk & Compliance Dashboard"))
    has_advanced_roles = models.BooleanField(default=False, help_text=_("Ability to assign Auditor and Compliance Officer roles"))
    has_custom_branding = models.BooleanField(default=False)
    has_priority_support = models.BooleanField(default=False)
    
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.name} (${self.price_monthly}/mo)"

    class Meta:
        db_table = 'subscription_plans'
        verbose_name = _('Subscription Plan')
        verbose_name_plural = _('Subscription Plans')


class SubscriptionTransaction(models.Model):
    """Records payments received from organizations."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey('Organization', on_delete=models.CASCADE, related_name='transactions')
    plan = models.ForeignKey(SubscriptionPlan, on_delete=models.SET_NULL, null=True)
    amount = models.DecimalField(max_digits=10, decimal_places=2, help_text=_("Amount paid"))
    reference = models.CharField(max_length=255, unique=True, help_text=_("Payment provider reference/ID"))
    provider = models.CharField(max_length=50, default='paystack', choices=[('paystack', 'Paystack'), ('stripe', 'Stripe')])
    status = models.CharField(max_length=20, default='success')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'subscription_transactions'
        verbose_name = _('Subscription Transaction')
        verbose_name_plural = _('Subscription Transactions')
        ordering = ['-created_at']

    def __str__(self):
        return f"{self.organization.name} - {self.amount} ({self.created_at.date()})"


class Organization(models.Model):
    """
    Organization model - represents a company or organization.
    Each user belongs to one organization.
    """
    
    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False
    )

    subscription_plan = models.ForeignKey(
        'SubscriptionPlan',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='organizations'
    )

    # Billing - Paystack
    paystack_customer_id = models.CharField(max_length=255, blank=True, null=True)
    paystack_subscription_code = models.CharField(max_length=255, blank=True, null=True)

    # Billing - General
    subscription_status = models.CharField(
        max_length=20, 
        default='inactive',
        choices=[
            ('active', _('Active')),
            ('inactive', _('Inactive')),
            ('past_due', _('Past Due')),
            ('cancelled', _('Cancelled')),
        ]
    )
    
    name = models.CharField(
        max_length=200,
        unique=True,
        help_text=_("Organization name")
    )
    
    code = models.CharField(
        max_length=20,
        unique=True,
        help_text=_("Unique organization code for signup")
    )
    
    logo = CloudinaryField(
        'logo',
        folder='organizations/logos',
        resource_type='auto',
        null=True,
        blank=True,
        help_text=_("Organization logo")
    )
    
    description = models.TextField(
        blank=True,
        help_text=_("Organization description")
    )

    class Industry(models.TextChoices):
        TECHNOLOGY = 'TECH', _('Technology')
        FINANCE = 'FIN', _('Finance & Banking')
        HEALTHCARE = 'HEALTH', _('Healthcare')
        EDUCATION = 'EDU', _('Education')
        MANUFACTURING = 'MANU', _('Manufacturing')
        RETAIL = 'RETAIL', _('Retail & E-commerce')
        CONSULTING = 'CONSULT', _('Consulting')
        OTHER = 'OTHER', _('Other')

    industry = models.CharField(
        max_length=20,
        choices=Industry.choices,
        default=Industry.OTHER,
        help_text=_("Primary industry")
    )

    website = models.URLField(
        blank=True,
        null=True,
        help_text=_("Official website URL")
    )

    size = models.CharField(
        max_length=50,
        blank=True,
        null=True,
        help_text=_("Company size (e.g., 10-50 employees)")
    )

    headquarters = models.CharField(
        max_length=255,
        blank=True,
        null=True,
        help_text=_("HQ Location (City, Country)")
    )
    
    timezone = models.CharField(
        max_length=50,
        default='UTC',
        help_text=_("Organization default timezone")
    )
    
    is_active = models.BooleanField(
        default=True,
        help_text=_("Is this organization active?")
    )
    
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def get_plan(self):
        """Return the subscription plan or a very restrictive default if None."""
        if self.subscription_plan:
            return self.subscription_plan
        # Return a 'Dummy' plan object for organizations with no plan set
        return SubscriptionPlan(
            name="No Plan", 
            max_users=5, 
            max_projects=0, 
            max_storage_mb=50,
            has_analytics=False,
            has_governance_suite=False,
            has_advanced_roles=False
        )

    def can_add_user(self):
        plan = self.get_plan()
        if plan.max_users == -1:
            return True
        return self.members.count() < plan.max_users

    def can_create_project(self):
        plan = self.get_plan()
        if plan.max_projects == -1:
            return True
        # Count projects where this org is the host
        return self.hosted_projects.count() < plan.max_projects

    def has_feature(self, feature_name):
        plan = self.get_plan()
        return getattr(plan, feature_name, False)
    
    def get_storage_usage(self):
        """Calculate total storage used by all projects hosted by this organization in MB."""
        total_bytes = 0
        try:
            # Optimize: use select_related or prefetch_related if called in a loop, 
            # but here we iterate over hosted projects.
            for project in self.hosted_projects.all():
                # Standard Project Files
                for project_file in project.files.all():
                    try:
                        if project_file.file:
                            # CloudinaryResource uses .bytes
                            if hasattr(project_file.file, 'bytes'):
                                total_bytes += project_file.file.bytes
                            elif hasattr(project_file.file, 'size'):
                                total_bytes += project_file.file.size
                    except Exception:
                        continue
                
                # Compliance Evidence Files
                for requirement in project.compliance_requirements.all():
                    for evidence in requirement.evidence.all():
                        try:
                            if evidence.document:
                                if hasattr(evidence.document, 'bytes'):
                                    total_bytes += evidence.document.bytes
                                elif hasattr(evidence.document, 'size'):
                                    total_bytes += evidence.document.size
                        except Exception:
                            continue
        except Exception:
            # Final fallback to ensure no 500 error
            return 0
            
        return round(total_bytes / (1024 * 1024), 2)
    
    def get_storage_usage_percentage(self):
        """Return percentage of storage used."""
        plan = self.get_plan()
        if plan.max_storage_mb <= 0:
            return 0
        usage = self.get_storage_usage()
        return min(100, int((usage / plan.max_storage_mb) * 100))

    class Meta:
        db_table = 'organizations'
        verbose_name = _('Organization')
        verbose_name_plural = _('Organizations')
        ordering = ['name']
    
    def __str__(self):
        return self.name


class Department(models.Model):
    """
    Department model - represents departments within an organization.
    Example: Engineering, Sales, Marketing, HR
    """
    
    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False
    )
    
    organization = models.ForeignKey(
        Organization,
        on_delete=models.CASCADE,
        related_name='departments',
        help_text=_("Organization this department belongs to")
    )
    
    name = models.CharField(
        max_length=200,
        help_text=_("Department name")
    )
    
    description = models.TextField(
        blank=True,
        help_text=_("Department description")
    )
    
    head = models.ForeignKey(
        'accounts.User',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='headed_departments',
        help_text=_("Department head")
    )
    
    is_active = models.BooleanField(
        default=True,
        help_text=_("Is this department active?")
    )
    
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    
    class Meta:
        db_table = 'departments'
        verbose_name = _('Department')
        verbose_name_plural = _('Departments')
        ordering = ['organization', 'name']
        unique_together = [['organization', 'name']]
    
    def __str__(self):
        return f"{self.name} ({self.organization.name})"
    
    @property
    def member_count(self):
        """Return total number of members in all teams under this department."""
        return sum(team.members.count() for team in self.teams.all())


class Team(models.Model):
    """
    Team model - represents teams within departments.
    Example: Backend Team, Frontend Team, Sales Team A
    """
    
    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False
    )
    
    department = models.ForeignKey(
        Department,
        on_delete=models.CASCADE,
        related_name='teams',
        help_text=_("Department this team belongs to")
    )
    
    name = models.CharField(
        max_length=200,
        help_text=_("Team name")
    )
    
    description = models.TextField(
        blank=True,
        help_text=_("Team description")
    )
    
    manager = models.ForeignKey(
        'accounts.User',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='managed_teams',
        help_text=_("Team manager")
    )
    
    members = models.ManyToManyField(
        'accounts.User',
        related_name='teams',
        blank=True,
        help_text=_("Team members")
    )
    
    is_active = models.BooleanField(
        default=True,
        help_text=_("Is this team active?")
    )
    
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    
    class Meta:
        db_table = 'teams'
        verbose_name = _('Team')
        verbose_name_plural = _('Teams')
        ordering = ['department', 'name']
        unique_together = [['department', 'name']]
    
    def __str__(self):
        return f"{self.name} ({self.department.name})"
    
    @property
    def member_count(self):
        """Return number of members in this team."""
        return self.members.count()
    
    @property
    def organization(self):
        """Get the organization through the department."""
        return self.department.organization


class SharedProject(models.Model):
    """
    SharedProject model - connects multiple organizations for collaboration.
    """
    
    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False
    )
    
    name = models.CharField(
        max_length=200,
        help_text=_("Project name")
    )
    
    description = models.TextField(
        blank=True,
        help_text=_("Project description")
    )
    
    host_organization = models.ForeignKey(
        Organization,
        on_delete=models.CASCADE,
        related_name='hosted_projects',
        help_text=_("Organization that owns this project")
    )
    
    guest_organizations = models.ManyToManyField(
        Organization,
        related_name='guest_projects',
        blank=True,
        help_text=_("Organizations invited to collaborate")
    )
    
    created_by = models.ForeignKey(
        'accounts.User',
        on_delete=models.SET_NULL,
        null=True,
        related_name='created_projects',
        help_text=_("User who created this project")
    )
    
    members = models.ManyToManyField(
        'accounts.User',
        related_name='shared_projects',
        blank=True,
        help_text=_("Selected members from all organizations involved")
    )
    
    access_code = models.CharField(
        max_length=50,
        unique=True,
        null=True,
        blank=True,
        help_text=_("Code for other organizations to join")
    )
    
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    
    class Meta:
        db_table = 'shared_projects'
        verbose_name = _('Shared Project')
        verbose_name_plural = _('Shared Projects')
        ordering = ['-created_at']
    
    def save(self, *args, **kwargs):
        if not self.access_code:
            import secrets
            import string
            # Generate a readable but secure code: PROJECT-XXXX-XXXX
            alphabet = string.ascii_uppercase + string.digits
            code = ''.join(secrets.choice(alphabet) for _ in range(8))
            self.access_code = f"PROJ-{code[:4]}-{code[4:]}"
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.name} (Hosted by {self.host_organization.name})"


class ProjectFile(models.Model):
    """Files shared specifically within a shared project."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(SharedProject, on_delete=models.CASCADE, related_name='files')
    uploader = models.ForeignKey('accounts.User', on_delete=models.CASCADE)
    file = CloudinaryField(
        'file',
        folder='projects/files',
        resource_type='auto',
        help_text=_("Shared file")
    )
    name = models.CharField(max_length=255)
    description = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']


class ProjectMeeting(models.Model):
    """Meetings scheduled for a shared project."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(SharedProject, on_delete=models.CASCADE, related_name='meetings')
    organizer = models.ForeignKey('accounts.User', on_delete=models.CASCADE)
    title = models.CharField(max_length=255)
    description = models.TextField(blank=True)
    start_time = models.DateTimeField()
    end_time = models.DateTimeField()
    meeting_link = models.URLField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['start_time']


class ProjectTask(models.Model):
    """Tasks assigned within a shared project."""
    class TaskStatus(models.TextChoices):
        TODO = 'TODO', _('To Do')
        IN_PROGRESS = 'IN_PROGRESS', _('In Progress')
        COMPLETED = 'COMPLETED', _('Completed')
        ON_HOLD = 'ON_HOLD', _('On Hold')

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(SharedProject, on_delete=models.CASCADE, related_name='tasks')
    creator = models.ForeignKey('accounts.User', on_delete=models.CASCADE, related_name='created_tasks')
    assigned_to = models.ForeignKey('accounts.User', on_delete=models.SET_NULL, null=True, blank=True, related_name='assigned_tasks')
    title = models.CharField(max_length=255)
    description = models.TextField(blank=True)
    status = models.CharField(max_length=20, choices=TaskStatus.choices, default=TaskStatus.TODO)
    due_date = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['due_date', 'created_at']


class ProjectMilestone(models.Model):
    """Key milestones for a shared project to track progress."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(SharedProject, on_delete=models.CASCADE, related_name='milestones')
    title = models.CharField(max_length=255)
    description = models.TextField(blank=True)
    target_date = models.DateField()
    is_completed = models.BooleanField(default=False)
    completed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['target_date']

    def __str__(self):
        return f"{self.title} - {self.project.name}"


class ProjectRiskRegister(models.Model):
    """Tracks risks associated with a project."""
    class RiskCategory(models.TextChoices):
        FINANCIAL = 'FIN', _('Financial')
        SCHEDULE = 'SCH', _('Schedule')
        TECHNICAL = 'TEC', _('Technical')
        OPERATIONAL = 'OPE', _('Operational')
        COMPLIANCE = 'COM', _('Compliance')

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(SharedProject, on_delete=models.CASCADE, related_name='risks')
    category = models.CharField(max_length=3, choices=RiskCategory.choices)
    description = models.TextField()
    probability = models.IntegerField(choices=[(i, f'{i}%') for i in range(0, 101, 10)], help_text=_("Probability of occurrence"))
    impact = models.IntegerField(choices=[(1, _('Low')), (2, _('Medium')), (3, _('High')), (4, _('Critical'))])
    mitigation_plan = models.TextField()
    owner = models.ForeignKey('accounts.User', on_delete=models.SET_NULL, null=True, related_name='owned_risks')
    status = models.CharField(max_length=20, default='Open')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'project_risks'
        verbose_name = _('Project Risk')
        verbose_name_plural = _('Project Risks')


class AuditTrail(models.Model):
    """Records audit activities and findings for a project."""
    class AuditType(models.TextChoices):
        PROJECT = 'PROJ', _('Project')
        DOCUMENT = 'DOC', _('Document')
        FINANCIAL = 'FIN', _('Financial')
        COMPLIANCE = 'COMP', _('Compliance')

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(SharedProject, on_delete=models.CASCADE, related_name='audits')
    audit_type = models.CharField(max_length=4, choices=AuditType.choices)
    auditor = models.ForeignKey('accounts.User', on_delete=models.SET_NULL, null=True, related_name='audits_conducted')
    audit_date = models.DateTimeField()
    findings = models.JSONField(default=list, help_text=_("Structured findings and observations"))
    recommendations = models.TextField()
    risk_rating = models.CharField(max_length=20, choices=[
        ('LOW', _('Low')),
        ('MEDIUM', _('Medium')),
        ('HIGH', _('High')),
        ('CRITICAL', _('Critical')),
    ])
    follow_up_date = models.DateField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'audit_trails'
        verbose_name = _('Audit Trail')
        verbose_name_plural = _('Audit Trails')


class ControlTest(models.Model):
    """Tests specific controls within a project."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(SharedProject, on_delete=models.CASCADE, related_name='control_tests')
    control_objective = models.TextField()
    test_procedure = models.TextField()
    sample_size = models.IntegerField()
    exceptions_found = models.IntegerField(default=0)
    test_result = models.CharField(max_length=20, choices=[
        ('PASS', _('Pass')),
        ('FAIL', _('Fail')),
        ('PARTIAL', _('Partially Effective')),
    ])
    evidence_reference = models.URLField(blank=True, help_text=_("Link to evidence document or location"))
    tester = models.ForeignKey('accounts.User', on_delete=models.SET_NULL, null=True, related_name='controls_tested')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'control_tests'
        verbose_name = _('Control Test')
        verbose_name_plural = _('Control Tests')

    @property
    def success_rate(self):
        if self.sample_size <= 0:
            return 0
        successes = max(0, self.sample_size - self.exceptions_found)
        return int((successes / self.sample_size) * 100)


class ComplianceRequirement(models.Model):
    """Regulatory requirements applicable to a project."""
    REGULATIONS = [
        ('SOX', 'Sarbanes-Oxley'),
        ('GDPR', 'GDPR'),
        ('HIPAA', 'HIPAA'),
        ('PCI', 'PCI-DSS'),
        ('ISO27001', 'ISO 27001'),
    ]
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(SharedProject, on_delete=models.CASCADE, related_name='compliance_requirements')
    regulation = models.CharField(max_length=20, choices=REGULATIONS)
    requirement_id = models.CharField(max_length=50)
    requirement_text = models.TextField()
    applicable = models.BooleanField(default=True)
    owner = models.ForeignKey('accounts.User', on_delete=models.SET_NULL, null=True, related_name='owned_compliance_reqs')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'compliance_requirements'
        verbose_name = _('Compliance Requirement')
        verbose_name_plural = _('Compliance Requirements')


class ComplianceEvidence(models.Model):
    """Evidence supporting compliance with a requirement."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    requirement = models.ForeignKey(ComplianceRequirement, on_delete=models.CASCADE, related_name='evidence')
    evidence_type = models.CharField(max_length=50)
    document = CloudinaryField(
        'document',
        folder='compliance_evidence',
        resource_type='auto',
        null=True,
        blank=True
    )
    uploaded_by = models.ForeignKey('accounts.User', on_delete=models.SET_NULL, null=True)
    upload_date = models.DateTimeField(auto_now_add=True)
    validity_period = models.DateField(help_text=_("When this evidence expires"))
    review_status = models.CharField(max_length=20, default='Pending', choices=[
        ('PENDING', _('Pending')),
        ('APPROVED', _('Approved')),
        ('REJECTED', _('Rejected')),
    ])

    class Meta:
        db_table = 'compliance_evidence'
        verbose_name = _('Compliance Evidence')
        verbose_name_plural = _('Compliance Evidences')


from django.db.models.signals import m2m_changed, post_delete, pre_save
from django.dispatch import receiver
from django.urls import reverse
import cloudinary.uploader

@receiver(pre_save, sender=Organization)
def delete_old_org_logo_on_change(sender, instance, **kwargs):
    if not instance.pk:
        return False

    try:
        old_logo = Organization.objects.get(pk=instance.pk).logo
    except Organization.DoesNotExist:
        return False

    new_logo = instance.logo
    if old_logo and old_logo != new_logo:
        try:
            cloudinary.uploader.destroy(old_logo.public_id)
        except Exception:
            try:
                cloudinary.uploader.destroy(old_logo.name)
            except Exception as e:
                print(f"Cloudinary cleanup error: {e}")

@receiver(post_delete, sender=Organization)
def delete_org_logo_from_cloudinary(sender, instance, **kwargs):
    if instance.logo:
        try:
            cloudinary.uploader.destroy(instance.logo.public_id)
        except Exception as e:
            try:
                cloudinary.uploader.destroy(instance.logo.name)
            except:
                print(f"Cloudinary deletion error: {e}")

@receiver(post_delete, sender=ProjectFile)
def delete_project_file_from_cloudinary(sender, instance, **kwargs):
    if instance.file:
        try:
            cloudinary.uploader.destroy(instance.file.public_id, resource_type="auto")
        except Exception as e:
            try:
                cloudinary.uploader.destroy(instance.file.name, resource_type="auto")
            except:
                print(f"Project file deletion error: {e}")

@receiver(m2m_changed, sender=Team.members.through)
def notify_members_added_to_team(sender, instance, action, pk_set, **kwargs):
    if action == "post_add":
        from apps.accounts.models import Notification, User
        from asgiref.sync import async_to_sync
        from channels.layers import get_channel_layer
        
        channel_layer = get_channel_layer()
        
        for user_id in pk_set:
            try:
                user = User.objects.get(pk=user_id)
                # Team managers often add users, but we'll use instance manager if set
                sender_user = instance.manager
                
                notification = Notification.notify(
                    recipient=user,
                    sender=sender_user,
                    title=f"Joined Team: {instance.name}",
                    content=f"You have been added to the team {instance.name}.",
                    notification_type='MEMBERSHIP',
                    link=reverse('organizations:overview') # Link to org overview where teams are listed
                )
                
                # Broadcast via WebSocket
                async_to_sync(channel_layer.group_send)(
                    f"notifications_{user.id}",
                    {
                        'type': 'send_notification',
                        'id': str(notification.id),
                        'title': notification.title,
                        'content': notification.content,
                        'notification_type': notification.notification_type,
                        'link': notification.link,
                    }
                )
            except Exception as e:
                print(f"Error sending notification: {e}")

@receiver(m2m_changed, sender=SharedProject.members.through)
def notify_members_added_to_project(sender, instance, action, pk_set, **kwargs):
    if action == "post_add":
        from apps.accounts.models import Notification, User
        from asgiref.sync import async_to_sync
        from channels.layers import get_channel_layer
        
        channel_layer = get_channel_layer()
        
        for user_id in pk_set:
            try:
                user = User.objects.get(pk=user_id)
                # We don't have a clear "creator" but we can use project name
                link = reverse('organizations:shared_project_detail', kwargs={'pk': instance.pk})
                notification = Notification.notify(
                    recipient=user,
                    sender=instance.created_by if hasattr(instance, 'created_by') else None,
                    title=f"Joined Project: {instance.name}",
                    content=f"You have been added to the shared project {instance.name}.",
                    notification_type='PROJECT',
                    link=link
                )
                
                # Broadcast via WebSocket
                async_to_sync(channel_layer.group_send)(
                    f"notifications_{user.id}",
                    {
                        'type': 'send_notification',
                        'id': str(notification.id),
                        'title': notification.title,
                        'content': notification.content,
                        'notification_type': notification.notification_type,
                        'link': notification.link,
                    }
                )
            except Exception as e:
                print(f"Error sending notification: {e}")


class WorkspaceRemoval(models.Model):
    """A member removed by an administrator cannot rejoin using the shared code."""

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=('organization', 'user'), name='unique_workspace_removal'),
        ]


class ProjectRemoval(models.Model):
    """A previously removed member must be restored before using the project code."""

    project = models.ForeignKey(SharedProject, on_delete=models.CASCADE)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=('project', 'user'), name='unique_project_removal'),
        ]
