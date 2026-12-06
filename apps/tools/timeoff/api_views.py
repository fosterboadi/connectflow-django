from django.db import transaction
from django.db.models import Q
from rest_framework import viewsets, permissions, serializers, status
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from .services import can_review_leave, review_leave
from .models import LeaveType, LeaveRequest, LeaveBalance
from .serializers import LeaveTypeSerializer, LeaveRequestSerializer, LeaveBalanceSerializer

class LeaveTypeViewSet(viewsets.ModelViewSet):
    queryset = LeaveType.objects.all()
    serializer_class = LeaveTypeSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        return self.queryset.filter(organization=self.request.user.organization)

    def perform_create(self, serializer):
        if not (self.request.user.is_admin or self.request.user.role in ['SUPER_ADMIN', 'ORG_ADMIN', 'DEPT_HEAD']):
            raise PermissionDenied('Only authorized managers can manage leave types.')
        serializer.save(organization=self.request.user.organization)

    def perform_update(self, serializer):
        if not (self.request.user.is_admin or self.request.user.role in ['SUPER_ADMIN', 'ORG_ADMIN', 'DEPT_HEAD']):
            raise PermissionDenied('Only authorized managers can manage leave types.')
        serializer.save()

    def perform_destroy(self, instance):
        if not (self.request.user.is_admin or self.request.user.role in ['SUPER_ADMIN', 'ORG_ADMIN', 'DEPT_HEAD']):
            raise PermissionDenied('Only authorized managers can manage leave types.')
        instance.delete()

class LeaveRequestViewSet(viewsets.ModelViewSet):
    queryset = LeaveRequest.objects.all()
    serializer_class = LeaveRequestSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        user = self.request.user
        if not user.organization_id:
            return self.queryset.none()
        visible = Q(user=user)
        if can_review_leave(user):
            visible |= Q(leave_type__organization_id=user.organization_id)
        queryset = self.queryset.filter(visible, leave_type__organization_id=user.organization_id)
        if self.action in ('update', 'partial_update', 'cancel'):
            queryset = queryset.select_for_update()
        return queryset

    def perform_create(self, serializer):
        serializer.save(user=self.request.user)

    @transaction.atomic
    def update(self, request, *args, **kwargs):
        return super().update(request, *args, **kwargs)

    def perform_update(self, serializer):
        leave = serializer.instance
        if leave.user_id != self.request.user.pk or leave.status != LeaveRequest.Status.PENDING:
            raise PermissionDenied('You can edit only your own pending requests.')
        serializer.save()

    def perform_destroy(self, instance):
        raise PermissionDenied('Withdraw a pending request to preserve its history.')

    @action(detail=True, methods=['post'])
    @transaction.atomic
    def cancel(self, request, pk=None):
        leave = self.get_object()
        if leave.user_id != request.user.pk:
            raise PermissionDenied('You can withdraw only your own requests.')
        if leave.status == LeaveRequest.Status.PENDING:
            leave.status = LeaveRequest.Status.CANCELLED
            leave.save(update_fields=['status', 'updated_at'])
        elif leave.status != LeaveRequest.Status.CANCELLED:
            return Response({'detail': 'This request has already been reviewed.'}, status=status.HTTP_409_CONFLICT)
        return Response(self.get_serializer(leave).data)

    @action(detail=True, methods=['post'])
    def review(self, request, pk=None):
        leave = self.get_object()
        if not can_review_leave(request.user) or leave.user_id == request.user.pk:
            raise PermissionDenied('Only an authorized colleague can review this request.')
        decision = serializers.ChoiceField(choices=['approve', 'reject']).run_validation(request.data.get('decision'))
        updated, changed = review_leave(leave.pk, request.user, decision)
        expected = LeaveRequest.Status.APPROVED if decision == 'approve' else LeaveRequest.Status.REJECTED
        if not changed and updated.status != expected:
            return Response({'detail': 'This request has already been reviewed or withdrawn.'}, status=status.HTTP_409_CONFLICT)
        return Response(self.get_serializer(updated).data)


class LeaveBalanceViewSet(viewsets.ModelViewSet):
    queryset = LeaveBalance.objects.all()
    serializer_class = LeaveBalanceSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        if self.action == 'list' and self.request.query_params.get('mine') == 'true':
            return self.queryset.filter(user=self.request.user)
        if self.request.user.role in ['SUPER_ADMIN', 'ORG_ADMIN', 'DEPT_HEAD']:
            return self.queryset.filter(leave_type__organization=self.request.user.organization)
        return self.queryset.filter(user=self.request.user)

    def perform_create(self, serializer):
        if self.request.user.role not in ['SUPER_ADMIN', 'DEPT_HEAD', 'ORG_ADMIN']:
            raise PermissionDenied(
                'Only authorized managers can create leave balances.'
            )
        serializer.save()

    def perform_update(self, serializer):
        if self.request.user.role not in ['SUPER_ADMIN', 'DEPT_HEAD', 'ORG_ADMIN']:
            raise PermissionDenied(
                'Only authorized managers can update leave balances.'
            )
        serializer.save()
