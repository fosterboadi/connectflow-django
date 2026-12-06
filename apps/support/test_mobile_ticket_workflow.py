from django.test import override_settings
from django.urls import reverse
from rest_framework.test import APITestCase

from apps.accounts.models import User
from .models import Ticket, TicketMessage


@override_settings(SECURE_SSL_REDIRECT=False)
class MobileTicketWorkflowTests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='requester')
        self.staff = User.objects.create_user(username='staff', is_staff=True)
        self.client.force_authenticate(self.user)

    def test_can_create_ticket_with_message_and_reply(self):
        response = self.client.post(reverse('ticket-list'), {
            'subject': 'Billing help', 'category': 'BILLING', 'initial_message': 'Please review my invoice.',
        })
        self.assertEqual(response.status_code, 201, response.data)
        ticket = Ticket.objects.get(pk=response.data['id'])
        self.assertEqual(ticket.messages.get().content, 'Please review my invoice.')
        ticket.status = Ticket.Status.AWAITING_USER
        ticket.save(update_fields=['status'])
        reply = self.client.post(reverse('ticket-add-message', args=[ticket.pk]), {'content': 'More details'})
        self.assertEqual(reply.status_code, 201, reply.data)
        self.assertEqual(reply.data['ticket_status'], Ticket.Status.IN_PROGRESS)

    def test_requester_cannot_read_or_create_internal_note(self):
        ticket = Ticket.objects.create(requester=self.user, subject='Help')
        note = TicketMessage.objects.create(ticket=ticket, sender=self.staff, content='Private note', is_internal_note=True)
        response = self.client.get(reverse('ticket-detail', args=[ticket.pk]))
        self.assertEqual(response.data['messages'], [])
        self.assertEqual(self.client.get(reverse('ticket-message-detail', args=[note.pk])).status_code, 404)
        reply = self.client.post(reverse('ticket-add-message', args=[ticket.pk]), {'content': 'Note', 'is_internal_note': True})
        self.assertEqual(reply.status_code, 403)
