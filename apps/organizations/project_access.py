from django.db import transaction

from .models import ProjectRemoval, SharedProject


def can_manage_project_members(actor, project):
    if not actor.organization_id or not project.members.filter(pk=actor.pk).exists():
        return False
    return actor.is_manager or (actor.is_admin and actor.organization_id == project.host_organization_id)


@transaction.atomic
def remove_project_member(actor, project_id, member_id):
    from apps.chat_channels.models import Channel

    project = SharedProject.objects.select_for_update().get(pk=project_id)
    if not can_manage_project_members(actor, project):
        raise PermissionError('You cannot manage this project membership.')
    member = project.members.filter(pk=member_id).first()
    if member is None:
        return False
    if member.pk in (actor.pk, project.created_by_id) or member.is_superuser or member.role == member.Role.SUPER_ADMIN:
        raise PermissionError('This project member cannot be removed here.')

    ProjectRemoval.objects.get_or_create(project=project, user=member)
    project.members.remove(member)

    # Breakouts can be nested and inherit the access boundary of their parent.
    channel_ids = set(project.channels.values_list('pk', flat=True))
    frontier = channel_ids.copy()
    while frontier:
        frontier = set(Channel.objects.filter(parent_channel_id__in=frontier).values_list('pk', flat=True)) - channel_ids
        channel_ids.update(frontier)
    Channel.members.through.objects.filter(user_id=member.pk, channel_id__in=channel_ids).delete()
    return True


@transaction.atomic
def restore_project_member(actor, project_id, member_id):
    project = SharedProject.objects.select_for_update().get(pk=project_id)
    if not can_manage_project_members(actor, project):
        raise PermissionError('You cannot manage this project membership.')
    removal = ProjectRemoval.objects.select_related('user').filter(project=project, user_id=member_id).first()
    if not removal:
        return False
    member = removal.user
    if not member.is_active or not member.organization_id or not member.organization.is_active:
        raise PermissionError('This user must belong to an active workspace before they can be restored.')
    if member.organization_id != project.host_organization_id and not project.guest_organizations.filter(pk=member.organization_id).exists():
        raise PermissionError('This user’s workspace is no longer associated with the project.')
    project.members.add(member)
    removal.delete()
    return True
