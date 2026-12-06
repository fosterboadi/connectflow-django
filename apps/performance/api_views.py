from decimal import Decimal

from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from django.shortcuts import get_object_or_404
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from .permissions import PerformancePermissions
from .services.performance_scoring import PerformanceScoringService

from rest_framework import viewsets, permissions, filters, serializers
from apps.accounts.models import User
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

def managed_user(actor, user_id):
    target = get_object_or_404(User, pk=user_id, organization_id=actor.organization_id, is_active=True)
    if not actor.organization_id or not PerformancePermissions.can_assign_kpi(actor, target):
        raise PermissionDenied('You cannot manage performance for this member.')
    return target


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

    @action(detail=False, methods=['get'])
    def authoring(self, request):
        user = request.user
        allowed = bool(user.organization_id and PerformancePermissions.can_create_kpi_metric(user))
        users = User.objects.filter(organization_id=user.organization_id, is_active=True) if allowed else User.objects.none()
        return Response({
            'can_create': allowed,
            'metric_types': list(KPIMetric.MetricType.choices),
            'members': [{'id': target.pk, 'username': target.username} for target in users.order_by('username')
                        if PerformancePermissions.can_assign_kpi(user, target)],
        })

    @action(detail=False, methods=['post'])
    @transaction.atomic
    def author(self, request):
        user = request.user
        if not user.organization_id or not PerformancePermissions.can_create_kpi_metric(user):
            raise PermissionDenied('Only managers and administrators can create KPI metrics.')
        form = self.get_serializer(data={
            **{key: request.data[key] for key in ('name', 'description', 'metric_type', 'weight') if key in request.data},
            'organization': user.organization_id, 'created_by': user.pk,
        })
        form.is_valid(raise_exception=True)
        threshold = None
        if request.data.get('target_value') not in (None, ''):
            threshold = KPIThresholdSerializer(data={'target_value': request.data['target_value']})
            threshold.is_valid(raise_exception=True)
        elif form.validated_data.get('metric_type') == KPIMetric.MetricType.THRESHOLD:
            raise ValidationError({'target_value': 'Enter a target for a threshold KPI.'})
        metric = form.save()
        if threshold:
            threshold.save(metric=metric)
        PerformanceAuditLog.log_action(user.organization, user, PerformanceAuditLog.ActionType.METRIC_CREATED, metric=metric)
        return Response(self.get_serializer(metric).data, status=201)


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
        return queryset if user.is_admin else queryset.filter(Q(user=user) | Q(assigned_by=user))

    @action(detail=False, methods=['post'])
    @transaction.atomic
    def assign(self, request):
        user = request.user
        member_id = serializers.IntegerField(min_value=1, max_value=9223372036854775807).run_validation(request.data.get('user'))
        target = managed_user(user, member_id)
        metric_id = serializers.UUIDField().run_validation(request.data.get('metric'))
        metric = get_object_or_404(KPIMetric, pk=metric_id, organization_id=user.organization_id, is_active=True)
        period = serializers.RegexField(r'^[0-9]{4}-(?:0[1-9]|1[0-2]|Q[1-4])$', max_length=7).run_validation(request.data.get('review_period'))
        item, created = KPIAssignment.objects.get_or_create(metric=metric, user=target, review_period=period, defaults={'assigned_by': user})
        if created:
            PerformanceAuditLog.log_action(user.organization, user, PerformanceAuditLog.ActionType.ASSIGNMENT_CREATED,
                                           target_user=target, metric=metric, details={'review_period': period})
        return Response(self.get_serializer(item).data, status=201 if created else 200)


class PerformanceReviewViewSet(PerformanceBaseViewSet):
    queryset = PerformanceReview.objects.all()
    serializer_class = PerformanceReviewSerializer
    filterset_fields = ['status', 'user', 'reviewer']
    
    def get_queryset(self):
        return visible_reviews(self.request.user).prefetch_related('scores__metric').select_related('user', 'reviewer')

    @action(detail=False, methods=['post'])
    @transaction.atomic
    def author(self, request):
        user = request.user
        member_id = serializers.IntegerField(min_value=1, max_value=9223372036854775807).run_validation(request.data.get('user'))
        target = managed_user(user, member_id)
        start = serializers.DateField().run_validation(request.data.get('review_period_start'))
        end = serializers.DateField().run_validation(request.data.get('review_period_end'))
        if end < start:
            raise ValidationError({'review_period_end': 'Choose an end date on or after the start date.'})
        comments = serializers.CharField(max_length=5000, allow_blank=True).run_validation(request.data.get('comments', ''))
        review = PerformanceReview.objects.create(
            organization_id=user.organization_id, user=target, reviewer=user,
            review_period_start=start, review_period_end=end, comments=comments,
        )
        PerformanceScoringService.generate_review_scores(review, user)
        PerformanceAuditLog.log_action(user.organization, user, PerformanceAuditLog.ActionType.REVIEW_CREATED,
                                       target_user=target, review=review)
        return Response(self.get_serializer(review).data, status=201)

    @action(detail=True, methods=['post'], url_path='override-score')
    @transaction.atomic
    def override_score(self, request, pk=None):
        review = get_object_or_404(PerformanceReview.objects.select_for_update(), pk=self.get_object().pk)
        if not PerformancePermissions.can_edit_review(request.user, review):
            raise PermissionDenied('Only the reviewer or an administrator can override a draft score.')
        score_id = serializers.UUIDField().run_validation(request.data.get('score_id'))
        score = get_object_or_404(review.scores.all(), pk=score_id)
        value = serializers.DecimalField(max_digits=5, decimal_places=2, min_value=Decimal('0'), max_value=Decimal('100')).run_validation(request.data.get('score'))
        reason = serializers.CharField(max_length=1000).run_validation(request.data.get('reason'))
        PerformanceScoringService.override_score(score, value, reason, request.user)
        return Response(self.get_serializer(review).data)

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
