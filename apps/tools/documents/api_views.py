from uuid import UUID

from django.db import transaction
from django.db.models import Max
from django.http import FileResponse
from rest_framework import viewsets, permissions, filters, serializers, status
from rest_framework.decorators import action
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError
from rest_framework.response import Response

from .models import Folder, Document, DocumentVersion
from .serializers import FolderSerializer, DocumentSerializer, DocumentVersionSerializer


def collection_filter(request, queryset, name, lookup):
    value = request.query_params.get(name)
    if value is None:
        return queryset
    if value == 'root' and name in ('parent', 'folder'):
        return queryset.filter(**{f'{lookup}__isnull': True})
    try:
        return queryset.filter(**{lookup: UUID(value)})
    except ValueError:
        raise ValidationError({name: 'Select a valid folder or document.'})


def append_version(document, file, user, change_log=''):
    number = document.versions.aggregate(latest=Max('version_number'))['latest'] or 0
    version = DocumentVersion.objects.create(
        document=document, file=file, created_by=user, version_number=number + 1,
        file_name=file.name, file_size=file.size, file_type=(file.content_type or '')[:100],
        change_log=change_log,
    )
    document.current_version = version
    document.save(update_fields=['current_version', 'updated_at'])
    return version


class FolderViewSet(viewsets.ModelViewSet):
    queryset = Folder.objects.all()
    serializer_class = FolderSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        queryset = self.queryset.filter(organization_id=self.request.user.organization_id)
        return collection_filter(self.request, queryset, 'parent', 'parent_id') if self.action == 'list' else queryset

    def perform_create(self, serializer):
        if not self.request.user.organization_id:
            raise PermissionDenied("Join a workspace before creating library items.")
        serializer.save(
            created_by=self.request.user,
            organization=self.request.user.organization
        )

    def perform_update(self, serializer):
        if serializer.instance.created_by_id != self.request.user.id and not self.request.user.is_admin:
            raise PermissionDenied(
                'Only the folder creator or an administrator can edit this folder.'
            )
        serializer.save()

    def perform_destroy(self, instance):
        if instance.created_by_id != self.request.user.id and not self.request.user.is_admin:
            raise PermissionDenied(
                'Only the folder creator or an administrator can delete this folder.'
            )
        instance.delete()

class DocumentViewSet(viewsets.ModelViewSet):
    queryset = Document.objects.all()
    serializer_class = DocumentSerializer
    permission_classes = [permissions.IsAuthenticated]
    filter_backends = [filters.SearchFilter, filters.OrderingFilter]
    search_fields = ['title', 'description']

    def get_queryset(self):
        queryset = self.queryset.filter(organization_id=self.request.user.organization_id).select_related('current_version', 'folder', 'created_by')
        return collection_filter(self.request, queryset, 'folder', 'folder_id') if self.action == 'list' else queryset

    def perform_create(self, serializer):
        if not self.request.user.organization_id:
            raise PermissionDenied("Join a workspace before creating library items.")
        serializer.save(
            created_by=self.request.user,
            organization=self.request.user.organization
        )

    @action(detail=False, methods=['post'])
    @transaction.atomic
    def upload(self, request):
        organization_id = request.user.organization_id
        if not organization_id:
            raise PermissionDenied('Join a workspace before uploading documents.')
        fields = self.get_serializer(data=request.data)
        fields.is_valid(raise_exception=True)
        file = self._validated_file()
        document = fields.save(created_by=request.user, organization_id=organization_id)
        append_version(document, file, request.user, 'Initial upload')
        return Response(self.get_serializer(document).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=['post'], url_path='upload-version')
    @transaction.atomic
    def upload_version(self, request, pk=None):
        document = self.get_object()
        if document.created_by_id != request.user.pk and not request.user.is_admin:
            raise PermissionDenied('Only the document creator or a workspace administrator can add a version.')
        try:
            document = Document.objects.select_for_update().get(
                pk=document.pk, organization_id=request.user.organization_id,
            )
        except Document.DoesNotExist:
            raise NotFound("This document is no longer available.")
        file = self._validated_file()
        change_log = serializers.CharField(max_length=1000, allow_blank=True).run_validation(request.data.get('change_log', ''))
        version = append_version(document, file, request.user, change_log)
        return Response(DocumentVersionSerializer(version, context=self.get_serializer_context()).data,
                        status=status.HTTP_201_CREATED)

    def _validated_file(self):
        file = serializers.FileField().run_validation(self.request.FILES.get('file'))
        if file.size > 100 * 1024 * 1024:
            raise ValidationError({'file': 'Choose a file no larger than 100 MB.'})
        return file

    def perform_update(self, serializer):
        if serializer.instance.created_by_id != self.request.user.id and not self.request.user.is_admin:
            raise PermissionDenied(
                'Only the document creator or an administrator can edit this document.'
            )
        serializer.save()

    def perform_destroy(self, instance):
        if instance.created_by_id != self.request.user.id and not self.request.user.is_admin:
            raise PermissionDenied(
                'Only the document creator or an administrator can delete this document.'
            )
        instance.delete()

class DocumentVersionViewSet(viewsets.ModelViewSet):
    queryset = DocumentVersion.objects.all()
    serializer_class = DocumentVersionSerializer
    permission_classes = [permissions.IsAuthenticated]
    http_method_names = ['get', 'head', 'options']

    def get_queryset(self):
        queryset = self.queryset.filter(document__organization_id=self.request.user.organization_id)
        return collection_filter(self.request, queryset, 'document', 'document_id') if self.action == 'list' else queryset

    @action(detail=True, methods=['get'])
    def download(self, request, pk=None):
        version = self.get_object()
        try:
            return FileResponse(
                version.file.open('rb'), as_attachment=True,
                filename=version.file_name, content_type='application/octet-stream',
                headers={'Cache-Control': 'private, no-store', 'X-Content-Type-Options': 'nosniff'},
            )
        except FileNotFoundError:
            raise NotFound('This document file is no longer available.')
