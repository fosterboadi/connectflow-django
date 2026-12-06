from .models import Booking


def can_review_booking(user):
    return user.organization_id is not None and user.is_admin


def has_booking_conflict(booking):
    return Booking.objects.filter(
        resource_id=booking.resource_id,
        status__in=(Booking.Status.PENDING, Booking.Status.CONFIRMED),
        start_time__lt=booking.end_time, end_time__gt=booking.start_time,
    ).exclude(pk=booking.pk).exists()
