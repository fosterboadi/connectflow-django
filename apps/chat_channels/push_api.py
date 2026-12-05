from django.conf import settings
from rest_framework import serializers, status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from .models import ChatPushDevice


class PushDeviceSerializer(serializers.Serializer):
    token = serializers.RegexField(r'\A(?:ExpoPushToken|ExponentPushToken)\[[A-Za-z0-9_-]+\]\Z', max_length=255)


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def register_push_device(request):
    if not settings.CONNECTFLOW_CHAT_PUSH_ENABLED:
        return Response({'detail': 'Chat push is currently unavailable.'}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
    data = PushDeviceSerializer(data=request.data)
    data.is_valid(raise_exception=True)
    ChatPushDevice.objects.update_or_create(token=data.validated_data['token'], defaults={'user': request.user})
    return Response(status=status.HTTP_204_NO_CONTENT)


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def unregister_push_device(request):
    data = PushDeviceSerializer(data=request.data)
    data.is_valid(raise_exception=True)
    ChatPushDevice.objects.filter(user=request.user, token=data.validated_data['token']).delete()
    return Response(status=status.HTTP_204_NO_CONTENT)
