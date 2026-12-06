from django.db import transaction
from django.db.models import Q
from rest_framework import viewsets, permissions, filters, status
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from .models import Form, FormField, FormResponse
from .submission import validate_response_fields
from .serializers import FormSerializer, FormFieldSerializer, FormResponseSerializer

class FormViewSet(viewsets.ModelViewSet):
    queryset = Form.objects.all()
    serializer_class = FormSerializer
    permission_classes = [permissions.IsAuthenticated]
    filter_backends = [filters.SearchFilter, filters.OrderingFilter]
    search_fields = ['title', 'description']
    ordering_fields = ['created_at', 'title']

    def get_queryset(self):
        return self.queryset.filter(organization=self.request.user.organization)

    @action(detail=True, methods=['post'])
    @transaction.atomic
    def submit(self, request, pk=None):
        form = self.get_object()
        form = Form.objects.select_for_update().get(pk=form.pk, organization_id=request.user.organization_id)
        if not form.is_accepting_responses:
            return Response({'detail': 'This form is no longer accepting responses.'}, status=status.HTTP_409_CONFLICT)
        fields = list(form.fields.all())
        answers = validate_response_fields(fields, request.data.get('answers'))
        response = FormResponse.objects.create(
            form=form, user=None if form.allow_anonymous else request.user,
            is_anonymous=form.allow_anonymous, answers=answers,
        )
        if form.send_email_on_submit and form.notification_emails:
            from .emails import send_form_submission_notification
            transaction.on_commit(lambda: send_form_submission_notification(form, response), robust=True)
        return Response({'id': response.pk}, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=['get'], url_path='responses')
    def responses(self, request, pk=None):
        form = self.get_object()
        if form.created_by_id != request.user.pk and not request.user.is_superuser:
            raise PermissionDenied('Only the form owner can review responses.')
        responses = form.responses.select_related('user').all()
        page = self.paginate_queryset(responses)
        records = FormResponseSerializer(page if page is not None else responses, many=True)
        return self.get_paginated_response(records.data) if page is not None else Response(records.data)

    def perform_create(self, serializer):
        serializer.save(
            created_by=self.request.user,
            organization=self.request.user.organization
        )

    def perform_update(self, serializer):
        if serializer.instance.created_by_id != self.request.user.id and not self.request.user.is_superuser:
            raise PermissionDenied('Only the form creator can edit this form.')
        serializer.save()

    def perform_destroy(self, instance):
        if instance.created_by_id != self.request.user.id and not self.request.user.is_superuser:
            raise PermissionDenied('Only the form creator can delete this form.')
        instance.delete()

class FormFieldViewSet(viewsets.ModelViewSet):
    queryset = FormField.objects.all()
    serializer_class = FormFieldSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        return self.queryset.filter(form__organization=self.request.user.organization)

    def perform_create(self, serializer):
        form = serializer.validated_data['form']
        if form.organization_id != self.request.user.organization_id:
            raise PermissionDenied('This form is outside your organization.')
        serializer.save()

    def _check_form_owner(self, instance):
        if instance.form.created_by_id != self.request.user.id and not self.request.user.is_superuser:
            raise PermissionDenied('Only the form creator can manage its fields.')

    def perform_update(self, serializer):
        self._check_form_owner(serializer.instance)
        serializer.save()

    def perform_destroy(self, instance):
        self._check_form_owner(instance)
        instance.delete()

class FormResponseViewSet(viewsets.ModelViewSet):
    queryset = FormResponse.objects.all()
    serializer_class = FormResponseSerializer
    permission_classes = [permissions.IsAuthenticated]
    http_method_names = ['get', 'head', 'options']

    def get_queryset(self):
        user = self.request.user
        if not user.organization_id:
            return self.queryset.none()
        organization_records = self.queryset.filter(form__organization_id=user.organization_id)
        if user.is_superuser:
            return organization_records
        return organization_records.filter(Q(form__created_by=user) | Q(user=user, is_anonymous=False))

    def perform_create(self, serializer):
        serializer.save(
            user=self.request.user,
            is_anonymous=False,
        )
