from django.db import transaction

from apps.accounts.models import User

from .models import Department, Team, WorkspaceRemoval


@transaction.atomic
def remove_workspace_member(actor, member_id):
    if not actor.organization_id or not actor.is_admin or actor.pk == member_id:
        raise PermissionError('Only an administrator can remove another member.')
    member = User.objects.select_for_update().filter(pk=member_id, organization_id=actor.organization_id).first()
    if not member or member.pk == actor.pk or member.is_superuser or member.is_staff or member.role == User.Role.SUPER_ADMIN:
        raise PermissionError('This member cannot be removed by a workspace administrator.')

    WorkspaceRemoval.objects.get_or_create(organization_id=actor.organization_id, user=member)
    Department.objects.filter(organization_id=actor.organization_id, head=member).update(head=None)
    Team.objects.filter(department__organization_id=actor.organization_id, manager=member).update(manager=None)
    member.teams.clear()
    member.channels.clear()
    member.shared_projects.clear()
    member.organization = None
    member.role = User.Role.TEAM_MEMBER
    member.save(update_fields=['organization', 'role'])
    return member


def send_workspace_invite(actor, email, invite_link):
    """Send the existing code-based invite and let an admin restore a removed member."""
    from django.conf import settings
    from django.core.mail import send_mail

    organization = actor.organization
    previous_removal = WorkspaceRemoval.objects.filter(organization=organization, user__email__iexact=email)
    if not actor.is_admin and previous_removal.exists():
        raise PermissionError('A workspace administrator must re-invite a removed member.')
    delivered = send_mail(
        subject=f'Invitation to join {organization.name} on ConnectFlow',
        message=f'You have been invited to join {organization.name}. Click here to join: {invite_link}',
        from_email=settings.DEFAULT_FROM_EMAIL,
        recipient_list=[email],
        fail_silently=False,
    )
    if not delivered:
        raise OSError('The mail service did not accept the invitation.')
    if actor.is_admin:
        previous_removal.delete()
