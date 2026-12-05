from django.apps import AppConfig


class ChatChannelsConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'apps.chat_channels'
    verbose_name = 'Chat Channels'

    def ready(self):
        from . import push  # noqa: F401
