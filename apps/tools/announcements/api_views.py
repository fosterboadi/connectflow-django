from django.db.models import Q
from django.utils import timezone
from rest_framework import viewsets, permissions, filters
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.exceptions import PermissionDenied
from .models import Announcement, AnnouncementReadReceipt
from .serializers import AnnouncementSerializer, AnnouncementReadReceiptSerializer

class AnnouncementViewSet(viewsets.ModelViewSet):
    queryset = Announcement.objects.all()
    serializer_class = AnnouncementSerializer
    permission_classes = [permissions.IsAuthenticated]
    filter_backends = [filters.SearchFilter, filters.OrderingFilter]
    search_fields = ['title', 'content']
    ordering_fields = ['created_at', 'priority']

    def get_queryset(self):
        user = self.request.user
        if not user.organization_id:
            return self.queryset.none()
        queryset = self.queryset.filter(organization_id=user.organization_id)
        if self.action == 'acknowledge' or not user.is_admin:
            now = timezone.now()
            queryset = queryset.filter(is_published=True).filter(
                Q(scheduled_at__isnull=True) | Q(scheduled_at__lte=now),
                Q(expires_at__isnull=True) | Q(expires_at__gte=now),
                Q(target_department__isnull=True) | Q(target_department__head=user)
                | Q(target_department__teams__members=user) | Q(target_department__teams__manager=user),
                Q(target_team__isnull=True) | Q(target_team__members=user) | Q(target_team__manager=user),
                Q(target_role='') | Q(target_role=user.role),
            ).distinct()
        return queryset

    @action(detail=True, methods=['post'])
    def acknowledge(self, request, pk=None):
        announcement = self.get_object()
        receipt, _ = AnnouncementReadReceipt.objects.get_or_create(announcement=announcement, user=request.user)
        AnnouncementReadReceipt.objects.filter(pk=receipt.pk, acknowledged_at__isnull=True).update(
            acknowledged_at=timezone.now(),
        )
        return Response(self.get_serializer(announcement).data)

    def perform_create(self, serializer):
        if not (self.request.user.is_admin or self.request.user.role == 'SUPER_ADMIN'):
            raise PermissionDenied(
                'Only organization administrators can create announcements.'
            )
        serializer.save(
            created_by=self.request.user,
            organization=self.request.user.organization
        )

    def perform_update(self, serializer):
        if not (self.request.user.is_admin or self.request.user.role == 'SUPER_ADMIN'):
            raise PermissionDenied(
                'Only organization administrators can edit announcements.'
            )
        serializer.save()

    def perform_destroy(self, instance):
        if not (self.request.user.is_admin or self.request.user.role == 'SUPER_ADMIN'):
            raise PermissionDenied(
                'Only organization administrators can delete announcements.'
            )
        instance.delete()

class AnnouncementReadReceiptViewSet(viewsets.ModelViewSet):
    queryset = AnnouncementReadReceipt.objects.all()
    serializer_class = AnnouncementReadReceiptSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        return self.queryset.filter(
            announcement__organization=self.request.user.organization,
            user=self.request.user,
        )

    def perform_create(self, serializer):
        serializer.save(user=self.request.user)
