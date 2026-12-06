from django.db import transaction
from django.db.models import Q
from rest_framework import viewsets, permissions, filters, serializers, status
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from .services import can_review_booking, has_booking_conflict
from .models import Resource, Booking
from .serializers import ResourceSerializer, BookingSerializer

class ResourceViewSet(viewsets.ModelViewSet):
    queryset = Resource.objects.all()
    serializer_class = ResourceSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        return self.queryset.filter(organization=self.request.user.organization)

    def perform_create(self, serializer):
        if not (self.request.user.is_admin or self.request.user.role == 'SUPER_ADMIN'):
            raise PermissionDenied('Only organization administrators can manage resources.')
        serializer.save(organization=self.request.user.organization)

    def perform_update(self, serializer):
        if not (self.request.user.is_admin or self.request.user.role == 'SUPER_ADMIN'):
            raise PermissionDenied('Only organization administrators can manage resources.')
        serializer.save()

    def perform_destroy(self, instance):
        if not (self.request.user.is_admin or self.request.user.role == 'SUPER_ADMIN'):
            raise PermissionDenied('Only organization administrators can manage resources.')
        instance.delete()

class BookingViewSet(viewsets.ModelViewSet):
    queryset = Booking.objects.all()
    serializer_class = BookingSerializer
    permission_classes = [permissions.IsAuthenticated]
    filter_backends = [filters.OrderingFilter]
    ordering_fields = ['start_time']

    def get_queryset(self):
        user = self.request.user
        if not user.organization_id:
            return self.queryset.none()
        visibility = Q(user=user)
        if can_review_booking(user):
            visibility |= Q(resource__organization_id=user.organization_id)
        queryset = self.queryset.filter(visibility, resource__organization_id=user.organization_id)
        if self.action in ('update', 'partial_update', 'cancel', 'review'):
            return queryset.select_for_update()
        return queryset

    @transaction.atomic
    def perform_create(self, serializer):
        resource = Resource.objects.select_for_update().get(pk=serializer.validated_data['resource'].pk)
        if resource.organization_id != self.request.user.organization_id or not resource.is_active:
            raise PermissionDenied('This resource is unavailable.')
        booking = Booking(resource=resource, **{
            name: serializer.validated_data[name] for name in ('start_time', 'end_time')
        })
        if has_booking_conflict(booking):
            raise ValidationError({'start_time': 'This resource is already booked during that time.'})
        serializer.save(
            user=self.request.user,
            status=Booking.Status.PENDING if resource.requires_approval else Booking.Status.CONFIRMED,
        )

    @transaction.atomic
    def update(self, request, *args, **kwargs):
        return super().update(request, *args, **kwargs)

    def perform_update(self, serializer):
        booking = serializer.instance
        if booking.user_id != self.request.user.pk or booking.status != Booking.Status.PENDING:
            raise PermissionDenied('You can edit only your own pending bookings.')
        resource = Resource.objects.select_for_update().get(pk=booking.resource_id)
        if not resource.is_active:
            raise PermissionDenied('This resource is unavailable.')
        updated = Booking(
            pk=booking.pk, resource=resource,
            start_time=serializer.validated_data.get('start_time', booking.start_time),
            end_time=serializer.validated_data.get('end_time', booking.end_time),
        )
        if has_booking_conflict(updated):
            raise ValidationError({'start_time': 'This resource is already booked during that time.'})
        serializer.save()

    def perform_destroy(self, instance):
        raise PermissionDenied('Cancel a booking to retain its history.')

    @action(detail=True, methods=['post'])
    @transaction.atomic
    def cancel(self, request, pk=None):
        booking = self.get_object()
        if booking.user_id != request.user.pk:
            raise PermissionDenied('You can cancel only your own bookings.')
        if booking.status in (Booking.Status.PENDING, Booking.Status.CONFIRMED):
            booking.status = Booking.Status.CANCELLED
            booking.save(update_fields=['status'])
        elif booking.status != Booking.Status.CANCELLED:
            return Response({'detail': 'This booking can no longer be cancelled.'}, status=status.HTTP_409_CONFLICT)
        return Response(self.get_serializer(booking).data)

    @action(detail=True, methods=['post'])
    @transaction.atomic
    def review(self, request, pk=None):
        booking = self.get_object()
        if not can_review_booking(request.user) or booking.user_id == request.user.pk:
            raise PermissionDenied('Only an authorized colleague can review this booking.')
        decision = serializers.ChoiceField(choices=['approve', 'reject']).run_validation(request.data.get('decision'))
        expected = Booking.Status.CONFIRMED if decision == 'approve' else Booking.Status.CANCELLED
        if booking.status == Booking.Status.PENDING:
            booking.status = expected
            booking.approved_by = request.user
            booking.save(update_fields=['status', 'approved_by'])
        elif booking.status != expected or booking.approved_by_id != request.user.pk:
            return Response({'detail': 'This booking has already been processed.'}, status=status.HTTP_409_CONFLICT)
        return Response(self.get_serializer(booking).data)
