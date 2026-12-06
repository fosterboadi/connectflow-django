from django.urls import reverse
from rest_framework.decorators import api_view, permission_classes
from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from apps.organizations.models import Organization, SubscriptionPlan, SubscriptionTransaction
from apps.support.models import Ticket
from .models import User
from .platform_admin_views import super_admin_check


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def administration_access(request):
    return Response({
        'billing': bool(request.user.organization_id and request.user.is_admin),
        'platform': super_admin_check(request.user),
    })


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def mobile_billing(request):
    user = request.user
    if not user.organization_id or not user.is_admin:
        raise PermissionDenied('Only organization administrators can view billing.')
    organization = user.organization
    plan = organization.subscription_plan
    return Response({
        'organization': organization.name,
        'status': organization.subscription_status,
        'current_plan': plan.name if plan else None,
        'plans': list(SubscriptionPlan.objects.filter(is_active=True).order_by('price_monthly', 'name')
                      .values('id', 'name', 'price_monthly', 'max_users', 'max_projects', 'max_storage_mb')),
        'payments': list(SubscriptionTransaction.objects.filter(organization=organization)
                         .values('id', 'amount', 'plan__name', 'provider', 'status', 'created_at')[:25]),
        'manage_path': reverse('organizations:billing_select_plan'),
    })


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def mobile_platform(request):
    if not super_admin_check(request.user):
        raise PermissionDenied('Only platform administrators can view this dashboard.')
    return Response({
        'organizations': Organization.objects.count(),
        'users': User.objects.count(),
        'tickets': Ticket.objects.count(),
        'payments': SubscriptionTransaction.objects.count(),
        'plans': SubscriptionPlan.objects.count(),
        'links': [
            {'label': label, 'path': reverse(route)} for label, route in (
                ('Platform dashboard', 'accounts:platform_dashboard'),
                ('Organizations and subscriptions', 'accounts:platform_org_list'),
                ('Users and permissions', 'accounts:platform_user_list'),
                ('Payment history', 'accounts:platform_payment_list'),
                ('Support tickets', 'support:platform_ticket_list'),
                ('Subscription plans', 'accounts:platform_plan_list'),
            )
        ],
    })
