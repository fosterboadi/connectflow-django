from django.utils import timezone
from rest_framework import serializers

from .services import can_review_leave
from .models import LeaveType, LeaveRequest, LeaveBalance
from apps.accounts.serializers import UserSerializer

class LeaveTypeSerializer(serializers.ModelSerializer):
    class Meta:
        model = LeaveType
        fields = ['id', 'organization', 'name', 'description', 'requires_approval', 'counts_as_leave', 'color']
        read_only_fields = ['organization']

class LeaveRequestSerializer(serializers.ModelSerializer):
    can_edit = serializers.SerializerMethodField()
    can_review = serializers.SerializerMethodField()
    user_details = UserSerializer(source='user', read_only=True)
    leave_type_details = LeaveTypeSerializer(source='leave_type', read_only=True)
    approved_by_details = UserSerializer(source='approved_by', read_only=True)

    class Meta:
        model = LeaveRequest
        fields = [
            'id', 'user', 'user_details', 'leave_type', 'leave_type_details', 
            'start_date', 'end_date', 'total_days', 'reason', 'status', 
            'approved_by', 'approved_by_details', 'rejection_reason', 'created_at', 'can_edit', 'can_review'
        ]
        read_only_fields = [
            'user', 'total_days', 'status', 'approved_by', 'rejection_reason', 'created_at'
        ]

    def get_can_edit(self, leave):
        request = self.context.get('request')
        return bool(request and leave.user_id == request.user.pk and leave.status == LeaveRequest.Status.PENDING)

    def get_can_review(self, leave):
        request = self.context.get('request')
        return bool(request and can_review_leave(request.user) and leave.user_id != request.user.pk
                    and leave.status == LeaveRequest.Status.PENDING)

    def validate(self, attrs):
        instance = self.instance
        start = attrs.get('start_date', instance.start_date if instance else None)
        end = attrs.get('end_date', instance.end_date if instance else None)
        leave_type = attrs.get('leave_type', instance.leave_type if instance else None)
        if start and end:
            days = (end - start).days + 1
            if not 1 <= days <= 999:
                raise serializers.ValidationError({'end_date': 'Choose an end date on or after the start date, up to 999 days.'})
            if start < timezone.now().date():
                raise serializers.ValidationError({'start_date': 'The start date cannot be in the past.'})
            request = self.context.get('request')
            if request and leave_type and leave_type.counts_as_leave:
                balance = LeaveBalance.objects.filter(
                    user=request.user, leave_type=leave_type, year=start.year,
                ).first()
                if balance and balance.remaining < days:
                    raise serializers.ValidationError({'leave_type': f'Only {balance.remaining} days remain.'})
            attrs['total_days'] = days
        return attrs

    def validate_leave_type(self, leave_type):
        request = self.context.get('request')
        if request and leave_type.organization_id != request.user.organization_id:
            raise serializers.ValidationError(
                'This leave type does not belong to your organization.'
            )
        return leave_type

class LeaveBalanceSerializer(serializers.ModelSerializer):
    leave_type_details = LeaveTypeSerializer(source='leave_type', read_only=True)
    remaining = serializers.ReadOnlyField()
    percent_used = serializers.ReadOnlyField()

    class Meta:
        model = LeaveBalance
        fields = [
            'id', 'user', 'leave_type', 'leave_type_details', 'year', 
            'total_allocated', 'used', 'remaining', 'percent_used'
        ]
        read_only_fields = ['user', 'used', 'remaining', 'percent_used']

    def validate_leave_type(self, leave_type):
        request = self.context.get('request')
        if request and leave_type.organization_id != request.user.organization_id:
            raise serializers.ValidationError(
                'This leave type does not belong to your organization.'
            )
        return leave_type
