from rest_framework import serializers
from .services import can_review_booking
from .models import Resource, Booking
from apps.accounts.serializers import UserSerializer

class ResourceSerializer(serializers.ModelSerializer):
    class Meta:
        model = Resource
        fields = [
            'id', 'organization', 'name', 'resource_type', 'description', 
            'location', 'capacity', 'is_active', 'requires_approval'
        ]
        read_only_fields = ['organization']

class BookingSerializer(serializers.ModelSerializer):
    can_edit = serializers.SerializerMethodField()
    can_cancel = serializers.SerializerMethodField()
    can_review = serializers.SerializerMethodField()

    user_details = UserSerializer(source='user', read_only=True)
    resource_details = ResourceSerializer(source='resource', read_only=True)
    approved_by_details = UserSerializer(source='approved_by', read_only=True)

    class Meta:
        model = Booking
        fields = [
            'id', 'resource', 'resource_details', 'user', 'user_details', 
            'title', 'description', 'start_time', 'end_time', 'status', 
            'approved_by', 'approved_by_details', 'approval_notes', 'created_at', 'can_edit', 'can_cancel', 'can_review'
        ]
        read_only_fields = ['user', 'status', 'approved_by', 'approval_notes', 'created_at']

    def get_can_edit(self, booking):
        request = self.context.get('request')
        return bool(request and booking.user_id == request.user.pk and booking.status == Booking.Status.PENDING)

    def get_can_cancel(self, booking):
        request = self.context.get('request')
        return bool(request and booking.user_id == request.user.pk
                    and booking.status in (Booking.Status.PENDING, Booking.Status.CONFIRMED))

    def get_can_review(self, booking):
        request = self.context.get('request')
        return bool(request and can_review_booking(request.user) and booking.user_id != request.user.pk
                    and booking.status == Booking.Status.PENDING)

    def validate(self, attrs):
        start = attrs.get('start_time', self.instance.start_time if self.instance else None)
        end = attrs.get('end_time', self.instance.end_time if self.instance else None)
        if start and end and end <= start:
            raise serializers.ValidationError({'end_time': 'End time must be after start time.'})
        return attrs

    def validate_resource(self, resource):
        if self.instance and self.instance.resource_id != resource.pk:
            raise serializers.ValidationError('A booking cannot be moved to a different resource.')
        request = self.context.get('request')
        if request and resource.organization_id != request.user.organization_id:
            raise serializers.ValidationError(
                'This resource does not belong to your organization.'
            )
        return resource
