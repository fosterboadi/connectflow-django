from uuid import uuid4

from django.db import IntegrityError, transaction
from rest_framework import mixins, permissions, serializers, status, viewsets
from rest_framework.exceptions import PermissionDenied, ValidationError

from apps.organizations.models import Organization, SubscriptionPlan
from rest_framework.decorators import action, api_view, permission_classes
from rest_framework.response import Response
from rest_framework.authtoken.models import Token
from django.contrib.auth import authenticate
from django.utils import timezone
from .models import User, Notification
from .serializers import UserSerializer, NotificationSerializer

@api_view(['POST'])
@permission_classes([permissions.AllowAny])
def api_login(request):
    """
    Login endpoint for Postman/API testing
    POST /api/v1/login/
    Body: {"email": "user@example.com", "password": "password"}
    Returns: {"token": "abc123...", "user": {...}}
    """
    email = request.data.get('email')
    password = request.data.get('password')
    
    if not email or not password:
        return Response({
            'error': 'Email and password required'
        }, status=status.HTTP_400_BAD_REQUEST)
    
    # Authenticate user
    user = authenticate(request, username=email, password=password)
    
    if user is None:
        return Response({
            'error': 'Invalid credentials'
        }, status=status.HTTP_401_UNAUTHORIZED)
    
    # Set user ONLINE on API login
    user.status = User.Status.ONLINE
    user.last_seen = timezone.now()
    user.save(update_fields=['status', 'last_seen'])
    
    # Get or create token
    token, created = Token.objects.get_or_create(user=user)
    
    # Return token and user data
    serializer = UserSerializer(user)
    return Response({
        'token': token.key,
        'user': serializer.data
    })

@api_view(['POST'])
@permission_classes([permissions.IsAuthenticated])
def api_logout(request):
    """
    Logout endpoint - deletes the user's token
    POST /api/v1/logout/
    """
    # Set user OFFLINE on logout
    request.user.status = User.Status.OFFLINE
    request.user.last_seen = timezone.now()
    request.user.save(update_fields=['status', 'last_seen'])
    
    try:
        request.user.auth_token.delete()
        return Response({'message': 'Logged out successfully'})
    except:
        return Response({'message': 'Logged out'})

class UserViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, mixins.UpdateModelMixin, viewsets.GenericViewSet):
    queryset = User.objects.all()
    serializer_class = UserSerializer
    permission_classes = [permissions.IsAuthenticated]
    http_method_names = ['get', 'post', 'put', 'patch', 'head', 'options']

    def get_queryset(self):
        # Users can only see others in their organization
        if self.request.user.is_authenticated and self.request.user.organization_id:
            return User.objects.filter(organization_id=self.request.user.organization_id, is_active=True).order_by('first_name', 'last_name', 'username')
        return User.objects.none()

    def get_object(self):
        if self.kwargs.get(self.lookup_field) != str(self.request.user.pk):
            raise PermissionDenied('You can only update your own profile.')
        return self.request.user

    @action(detail=False, methods=['get'])
    def me(self, request):
        serializer = self.get_serializer(request.user)
        return Response(serializer.data)

    @action(detail=False, methods=['post'], url_path='workspace')
    def workspace(self, request):
        class WorkspaceInput(serializers.Serializer):
            code = serializers.CharField(max_length=20, required=False)
            name = serializers.CharField(max_length=200, required=False)

        form = WorkspaceInput(data=request.data)
        form.is_valid(raise_exception=True)
        code = form.validated_data.get('code')
        name = form.validated_data.get('name')
        if bool(code) == bool(name):
            raise ValidationError('Enter an organization code or a new workspace name.')

        try:
            with transaction.atomic():
                user = User.objects.select_for_update().get(pk=request.user.pk)
                if not user.email_verified:
                    raise PermissionDenied('Verify your email before setting up your workspace.')
                if user.organization_id:
                    if code and user.organization.code == code and user.organization.is_active:
                        return Response(self.get_serializer(user).data)
                    return Response(
                        {'detail': 'Your account already belongs to an organization.'},
                        status=status.HTTP_409_CONFLICT,
                    )
                if code:
                    organization = Organization.objects.filter(code=code, is_active=True).first()
                    if organization is None:
                        raise ValidationError({'code': 'Invalid or inactive organization code.'})
                    role = User.Role.TEAM_MEMBER
                else:
                    free_plan = SubscriptionPlan.objects.filter(price_monthly=0, is_active=True).first()
                    organization = Organization.objects.create(
                        name=name, code=uuid4().hex[:16].upper(), is_active=True,
                        subscription_plan=free_plan,
                        subscription_status='active' if free_plan else 'inactive',
                    )
                    role = User.Role.ORG_ADMIN
                user.organization = organization
                if user.role != User.Role.SUPER_ADMIN:
                    user.role = role
                user.save(update_fields=['organization', 'role'])
        except IntegrityError:
            return Response(
                {'detail': 'Could not create the workspace. Try a different name.'},
                status=status.HTTP_409_CONFLICT,
            )
        return Response(self.get_serializer(user).data)

    @action(detail=False, methods=['post'])
    def toggle_theme(self, request):
        user = request.user
        user.theme = 'DARK' if user.theme == 'LIGHT' else 'LIGHT'
        user.save()
        return Response({'status': 'theme updated', 'theme': user.theme})

class NotificationViewSet(viewsets.ModelViewSet):
    serializer_class = NotificationSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        return Notification.objects.filter(recipient=self.request.user)

    @action(detail=False, methods=['post'])
    def mark_all_as_read(self, request):
        self.get_queryset().update(is_read=True)
        return Response({'status': 'all notifications marked as read'})
