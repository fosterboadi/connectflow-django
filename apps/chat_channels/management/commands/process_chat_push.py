from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from apps.chat_channels.push import drain_push_queue


class Command(BaseCommand):
    help = 'Submit due chat push deliveries and check due Expo receipts.'

    def handle(self, *args, **options):
        if not settings.CONNECTFLOW_CHAT_PUSH_ENABLED:
            raise CommandError('CONNECTFLOW_CHAT_PUSH_ENABLED is false.')
        drain_push_queue(limit=100)
