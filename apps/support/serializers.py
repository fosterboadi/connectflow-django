from rest_framework import serializers
from .models import Ticket, TicketMessage
from apps.accounts.serializers import UserSerializer

class TicketMessageSerializer(serializers.ModelSerializer):
    sender_details = UserSerializer(source='sender', read_only=True)
    
    class Meta:
        model = TicketMessage
        fields = ['id', 'ticket', 'sender', 'sender_details', 'content', 'attachment', 'is_internal_note', 'created_at']
        read_only_fields = ['sender', 'created_at']

class TicketSerializer(serializers.ModelSerializer):
    requester_details = UserSerializer(source='requester', read_only=True)
    assigned_to_details = UserSerializer(source='assigned_to', read_only=True)
    messages = serializers.SerializerMethodField()
    initial_message = serializers.CharField(write_only=True, required=False, max_length=10000)

    def get_messages(self, ticket):
        request = self.context.get('request')
        messages = ticket.messages.all()
        if not request or not (request.user.is_staff or request.user.role == 'SUPER_ADMIN'):
            messages = messages.filter(is_internal_note=False)
        return TicketMessageSerializer(messages, many=True, context=self.context).data

    def create(self, validated_data):
        content = validated_data.pop('initial_message', None)
        ticket = super().create(validated_data)
        if content:
            TicketMessage.objects.create(ticket=ticket, sender=ticket.requester, content=content)
        return ticket

    def validate(self, attrs):
        if self.instance is not None and 'initial_message' in attrs:
            raise serializers.ValidationError({'initial_message': 'Send a reply to update the conversation.'})
        request = self.context.get('request')
        if request and not (request.user.is_staff or request.user.role == 'SUPER_ADMIN'):
            fields = {'status', 'assigned_to', 'organization', 'priority'} & attrs.keys()
            if fields:
                raise serializers.ValidationError({field: 'This field is managed by support staff.' for field in fields})
        return attrs
    
    class Meta:
        model = Ticket
        fields = [
            'id', 'requester', 'requester_details', 'organization', 'subject', 
            'category', 'status', 'priority', 'is_priority_support', 
            'assigned_to', 'assigned_to_details', 'created_at', 'updated_at', 'messages', 'initial_message'
        ]
        read_only_fields = ['requester', 'is_priority_support', 'created_at', 'updated_at']
