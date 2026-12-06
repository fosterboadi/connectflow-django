from django.db import transaction
from django.db.models import F

from .models import LeaveBalance, LeaveRequest


def can_review_leave(user):
    return user.organization_id is not None and (user.is_admin or user.role == 'TEAM_MANAGER')


@transaction.atomic
def review_leave(leave_id, reviewer, decision):
    """Apply a decision once, even when a browser and a mobile client race."""
    leave = LeaveRequest.objects.select_for_update().get(
        pk=leave_id, leave_type__organization_id=reviewer.organization_id,
    )
    if leave.status != LeaveRequest.Status.PENDING:
        return leave, False
    if decision == 'approve' and leave.leave_type.counts_as_leave:
        balance, _ = LeaveBalance.objects.get_or_create(
            user_id=leave.user_id, leave_type_id=leave.leave_type_id, year=leave.start_date.year,
        )
        LeaveBalance.objects.filter(pk=balance.pk).update(used=F('used') + leave.total_days)
    leave.status = LeaveRequest.Status.APPROVED if decision == 'approve' else LeaveRequest.Status.REJECTED
    leave.approved_by = reviewer
    leave.save(update_fields=['status', 'approved_by', 'updated_at'])
    return leave, True
