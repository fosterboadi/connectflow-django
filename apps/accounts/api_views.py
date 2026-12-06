from urllib.parse import urlencode
from uuid import uuid4

from django.db import IntegrityError, transaction
from django.db.models import Q
from rest_framework import mixins, permissions, serializers, status, viewsets
from rest_framework.exceptions import PermissionDenied, ValidationError

from apps.organizations.member_access import remove_workspace_member, send_workspace_invite
from apps.organizations.models import Organization, SubscriptionPlan, WorkspaceRemoval
from rest_framework.decorators import action, api_view, permission_classes
from rest_framework.response import Response
from rest_framework.authtoken.models import Token
from django.contrib.auth import authenticate
from django.utils import timezone
from .models import User, Notification, PushDevice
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
    http_method_names = ['get', 'post', 'put', 'patch', 'delete', 'head', 'options']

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

    @action(detail=True, methods=['get'], url_path='directory-profile')
    def directory_profile(self, request, pk=None):
        from django.shortcuts import get_object_or_404

        if not pk or not pk.isascii() or not pk.isdecimal() or len(pk) > 18:
            from rest_framework.exceptions import NotFound
            raise NotFound()
        member = get_object_or_404(self.get_queryset(), pk=pk)
        return Response({
            'id': member.pk,
            'username': member.username,
            'full_name': member.get_full_name(),
            'professional_role': member.professional_role,
            'bio': member.bio,
        })

    @action(detail=False, methods=['get'], url_path='workspace-search')
    def workspace_search(self, request):
        from apps.chat_channels.api_views import ChannelViewSet
        from apps.organizations.models import SharedProject

        query = request.query_params.get('q', '').strip()
        if not query or not request.user.organization_id:
            return Response({'results': []})
        if len(query) > 120:
            raise ValidationError({'q': 'Use a search term of 120 characters or fewer.'})

        people = self.get_queryset().filter(
            Q(username__icontains=query) | Q(first_name__icontains=query)
            | Q(last_name__icontains=query) | Q(professional_role__icontains=query)
        )[:10]
        channels = ChannelViewSet.get_queryset_for_user(request.user).filter(
            Q(name__icontains=query) | Q(description__icontains=query)
        ).order_by('name')
        projects = SharedProject.objects.filter(members=request.user).filter(
            Q(name__icontains=query) | Q(description__icontains=query)
        ).order_by('name')[:10]

        results = [
            {'kind': 'person', 'id': str(member.pk), 'title': member.get_full_name() or member.username,
             'subtitle': member.professional_role}
            for member in people
        ]
        channel_results = []
        for channel in channels.iterator():
            if channel.can_user_view(request.user):
                channel_results.append({
                    'kind': 'channel', 'id': str(channel.pk), 'title': channel.name,
                    'subtitle': channel.get_channel_type_display(),
                })
                if len(channel_results) == 10:
                    break
        results.extend(channel_results)
        results.extend({'kind': 'project', 'id': str(project.pk), 'title': project.name,
                        'subtitle': project.description} for project in projects)
        return Response({'results': results})

    @action(detail=False, methods=['put', 'delete'], url_path='push-device')
    def push_device(self, request):
        field = serializers.RegexField(r'^(?:ExpoPushToken|ExponentPushToken)\[[A-Za-z0-9_-]+\]$', max_length=255)
        token = field.run_validation(request.data.get('token'))
        if request.method == 'DELETE':
            PushDevice.objects.filter(token=token, user=request.user).delete()
            return Response(status=status.HTTP_204_NO_CONTENT)
        platform = serializers.ChoiceField(choices=['android', 'ios']).run_validation(request.data.get('platform'))
        PushDevice.objects.update_or_create(token=token, defaults={'user': request.user, 'platform': platform})
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=False, methods=['get'], url_path='directory')
    def directory(self, request):
        queryset = self.get_queryset()
        page = self.paginate_queryset(queryset)
        results = [
            {'id': member.pk, 'username': member.username, 'full_name': member.get_full_name(), 'role': member.role,
             'can_manage': request.user.is_admin and member.pk != request.user.pk
             and not (member.is_staff or member.is_superuser or member.role == User.Role.SUPER_ADMIN)}
            for member in (page if page is not None else queryset)
        ]
        return self.get_paginated_response(results) if page is not None else Response(results)


    @action(detail=False, methods=['post'], url_path='invite-member')
    def invite_member(self, request):
        from apps.organizations.forms import InviteMemberForm

        user = request.user
        if not user.organization_id or not (user.is_admin or user.is_manager):
            raise PermissionDenied('Only administrators and managers can invite members.')
        if not user.organization.can_add_user():
            return Response({'detail': 'Your workspace has reached its seat limit.'}, status=status.HTTP_409_CONFLICT)
        form = InviteMemberForm(request.data, organization=user.organization)
        if not form.is_valid():
            raise ValidationError(form.errors)
        email = form.cleaned_data['email']
        params = urlencode({'code': user.organization.code, 'email': email})
        link = request.build_absolute_uri('/accounts/register/?' + params)
        try:
            send_workspace_invite(user, email, link)
        except PermissionError as error:
            raise PermissionDenied(str(error))
        except OSError:
            return Response({'detail': 'The invitation could not be delivered. Try again later.'},
                            status=status.HTTP_503_SERVICE_UNAVAILABLE)
        return Response({'detail': 'Invitation sent.'})

    @action(detail=True, methods=['patch', 'delete'], url_path='membership')
    @transaction.atomic
    def membership(self, request, pk=None):
        from django.shortcuts import get_object_or_404

        if not request.user.is_admin or not request.user.organization_id:
            raise PermissionDenied('Only workspace administrators can manage members.')
        if not pk or not pk.isascii() or not pk.isdecimal() or len(pk) > 18:
            from rest_framework.exceptions import NotFound
            raise NotFound()
        member = get_object_or_404(self.get_queryset().select_for_update(), pk=pk)
        if member.pk == request.user.pk or member.is_superuser or member.is_staff or member.role == User.Role.SUPER_ADMIN:
            raise PermissionDenied('This membership cannot be changed here.')
        if request.method == 'DELETE':
            try:
                remove_workspace_member(request.user, member.pk)
            except PermissionError as error:
                raise PermissionDenied(str(error))
            return Response(status=status.HTTP_204_NO_CONTENT)

        roles = [(value, label) for value, label in User.Role.choices if value != User.Role.SUPER_ADMIN]
        role = serializers.ChoiceField(choices=roles).run_validation(request.data.get('role'))
        if role in (User.Role.AUDITOR, User.Role.COMPLIANCE_OFFICER) and not request.user.organization.has_feature('has_advanced_roles'):
            raise PermissionDenied('This role requires the Advanced Roles feature.')
        member.role = role
        member.save(update_fields=['role'])
        return Response({'id': member.pk, 'role': member.role})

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
                    if WorkspaceRemoval.objects.filter(organization=organization, user=user).exists():
                        raise PermissionDenied('Your access to this organization was removed.')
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
