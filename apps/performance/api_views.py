from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from django.shortcuts import get_object_or_404
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from .permissions import PerformancePermissions
from .services.performance_scoring import PerformanceScoringService

from rest_framework import viewsets, permissions, filters
from django_filters.rest_framework import DjangoFilterBackend
from .models import (
    KPIMetric, KPIThreshold, KPIAssignment, 
    PerformanceReview, PerformanceScore, PerformanceAuditLog, Responsibility
)
from .serializers import (
    KPIMetricSerializer, KPIThresholdSerializer, KPIAssignmentSerializer, 
    PerformanceReviewSerializer, PerformanceScoreSerializer,
    PerformanceAuditLogSerializer, ResponsibilitySerializer
)

class PerformanceBaseViewSet(viewsets.ReadOnlyModelViewSet):
    permission_classes = [permissions.IsAuthenticated]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]

    def get_queryset(self):
        # Ensure users only see data from their organization
        return self.queryset.filter(organization=self.request.user.organization)

class KPIMetricViewSet(PerformanceBaseViewSet):
    queryset = KPIMetric.objects.all()
    serializer_class = KPIMetricSerializer
    filterset_fields = ['metric_type', 'is_active', 'role', 'team']
    search_fields = ['name', 'description']

class KPIThresholdViewSet(PerformanceBaseViewSet):
    queryset = KPIThreshold.objects.all()
    serializer_class = KPIThresholdSerializer

    def get_queryset(self):
        return self.queryset.filter(metric__organization=self.request.user.organization)

class KPIAssignmentViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = KPIAssignment.objects.all()
    serializer_class = KPIAssignmentSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        user = self.request.user
        queryset = self.queryset.filter(metric__organization_id=user.organization_id, user__organization_id=user.organization_id)
        return queryset if user.is_admin else queryset.filter(user=user)

class PerformanceReviewViewSet(PerformanceBaseViewSet):
    queryset = PerformanceReview.objects.all()
    serializer_class = PerformanceReviewSerializer
    filterset_fields = ['status', 'user', 'reviewer']
    
    def get_queryset(self):
        return visible_reviews(self.request.user).prefetch_related('scores__metric').select_related('user', 'reviewer')

    @action(detail=True, methods=['post'])
    @transaction.atomic
    def finalize(self, request, pk=None):
        review = self.get_object()
        review = get_object_or_404(PerformanceReview.objects.select_for_update(), pk=review.pk)
        if not PerformancePermissions.can_finalize_review(request.user, review):
            raise PermissionDenied('Only the reviewer or an administrator can finalize a draft review.')
        try:
            PerformanceScoringService.finalize_review(review, request.user)
        except ValueError as error:
            raise ValidationError(str(error))
        return Response(self.get_serializer(review).data)


def visible_reviews(user):
    queryset = PerformanceReview.objects.filter(organization_id=user.organization_id)
    return queryset if user.is_admin else queryset.filter(Q(user=user) | Q(reviewer=user))

class PerformanceScoreViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = PerformanceScore.objects.all()
    serializer_class = PerformanceScoreSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        return self.queryset.filter(review__in=visible_reviews(self.request.user)).select_related('metric')

class PerformanceAuditLogViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = PerformanceAuditLog.objects.all()
    serializer_class = PerformanceAuditLogSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        if not PerformancePermissions.can_view_audit_logs(self.request.user):
            raise PermissionDenied('Only administrators can see performance audit logs.')
        return self.queryset.filter(organization=self.request.user.organization)

class ResponsibilityViewSet(PerformanceBaseViewSet):
    queryset = Responsibility.objects.all()
    serializer_class = ResponsibilitySerializer
    filterset_fields = ['status', 'user']
    
    def get_queryset(self):
        user = self.request.user
        queryset = self.queryset.filter(organization_id=user.organization_id).select_related('user', 'assigned_by')
        if user.is_admin:
            return queryset
        return queryset.filter(Q(user=user) | Q(assigned_by=user))

    @action(detail=True, methods=['post'])
    @transaction.atomic
    def complete(self, request, pk=None):
        item = self.get_object()
        item = get_object_or_404(Responsibility.objects.select_for_update().select_related('user'), pk=item.pk)
        if item.user_id != request.user.pk and not PerformancePermissions.can_assign_kpi(request.user, item.user):
            raise PermissionDenied('Only the assignee or their manager can complete this responsibility.')
        if item.status != Responsibility.Status.COMPLETED:
            item.status = Responsibility.Status.COMPLETED
            item.completed_at = timezone.now()
            item.completed_by = request.user
            item.save(update_fields=['status', 'completed_at', 'completed_by', 'updated_at'])
        return Response(self.get_serializer(item).data)
