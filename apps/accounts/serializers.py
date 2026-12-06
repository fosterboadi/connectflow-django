from rest_framework import serializers
from .models import User, Notification

class UserSerializer(serializers.ModelSerializer):
    full_name = serializers.CharField(source='get_full_name', read_only=True)
    
    class Meta:
        model = User
        fields = [
            'id', 'username', 'email', 'first_name', 'last_name', 'full_name',
            'role', 'avatar', 'professional_role', 'bio', 
            'status', 'theme', 'timezone', 'organization', 'email_verified'
        ]
        read_only_fields = ['id', 'role', 'organization', 'email_verified']

    def get_avatar(self, obj):
        if obj.avatar:
            return obj.avatar.url
        return None

class NotificationSerializer(serializers.ModelSerializer):
    sender_name = serializers.ReadOnlyField(source='sender.username')
    
    class Meta:
        model = Notification
        fields = [
            'id', 'recipient', 'sender', 'sender_name', 'notification_type', 
            'title', 'content', 'link', 'is_read', 'created_at'
        ]
        read_only_fields = ['id', 'recipient', 'created_at']
