from django.db import transaction
from rest_framework import permissions, serializers, status, viewsets
from rest_framework.response import Response
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied
from .models import Ticket, TicketMessage
from .serializers import TicketSerializer, TicketMessageSerializer

class TicketViewSet(viewsets.ModelViewSet):
    serializer_class = TicketSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        user = self.request.user
        if user.is_staff or user.role == 'SUPER_ADMIN':
            return Ticket.objects.all()
        return Ticket.objects.filter(requester=user)

    @transaction.atomic
    def perform_create(self, serializer):
        serializer.save(requester=self.request.user)

    @action(detail=True, methods=['post'])
    @transaction.atomic
    def add_message(self, request, pk=None):
        ticket = self.get_queryset().select_for_update().get(pk=self.get_object().pk)
        fields = serializers.Serializer(data=request.data)
        fields.fields['content'] = serializers.CharField(max_length=10000)
        fields.fields['attachment'] = serializers.FileField(required=False)
        fields.fields['is_internal_note'] = serializers.BooleanField(default=False)
        fields.is_valid(raise_exception=True)
        data = fields.validated_data
        if data['is_internal_note'] and not (request.user.is_staff or request.user.role == 'SUPER_ADMIN'):
            raise PermissionDenied('Only support staff can add an internal note.')
        message = TicketMessage.objects.create(ticket=ticket, sender=request.user, **data)
        if request.user == ticket.requester and ticket.status == Ticket.Status.AWAITING_USER:
            ticket.status = Ticket.Status.IN_PROGRESS
            ticket.save(update_fields=['status', 'updated_at'])
        payload = TicketMessageSerializer(message, context=self.get_serializer_context()).data
        return Response({**payload, 'ticket_status': ticket.status}, status=status.HTTP_201_CREATED)

class TicketMessageViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = TicketMessageSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        user = self.request.user
        if user.is_staff or user.role == 'SUPER_ADMIN':
            return TicketMessage.objects.all()
        return TicketMessage.objects.filter(ticket__requester=user, is_internal_note=False)
