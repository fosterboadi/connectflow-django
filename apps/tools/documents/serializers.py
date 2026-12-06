from rest_framework import serializers
from rest_framework.reverse import reverse
from .models import Folder, Document, DocumentVersion
from apps.accounts.serializers import UserSerializer

class FolderSerializer(serializers.ModelSerializer):
    created_by_details = UserSerializer(source='created_by', read_only=True)
    full_path = serializers.ReadOnlyField()

    class Meta:
        model = Folder
        fields = [
            'id', 'organization', 'parent', 'name', 'description', 
            'created_by', 'created_by_details', 'full_path', 
            'created_at', 'updated_at'
        ]
        read_only_fields = ['organization', 'created_by', 'created_at', 'updated_at']

    def validate_parent(self, parent):
        request = self.context.get('request')
        if request and parent and parent.organization_id != request.user.organization_id:
            raise serializers.ValidationError('The parent folder must belong to your organization.')
        visited = {self.instance.pk} if self.instance else set()
        ancestor = parent
        while ancestor:
            if ancestor.pk in visited:
                raise serializers.ValidationError('Choose a folder outside this folder and its descendants.')
            visited.add(ancestor.pk)
            ancestor = ancestor.parent
        return parent


class DocumentVersionSerializer(serializers.ModelSerializer):
    created_by_details = UserSerializer(source='created_by', read_only=True)
    file_url = serializers.SerializerMethodField()

    def get_file_url(self, version):
        return reverse('document-version-download', args=[version.pk], request=self.context.get('request'))

    class Meta:
        model = DocumentVersion
        fields = [
            'id', 'document', 'version_number', 'file_url', 
            'file_name', 'file_size', 'file_type', 'change_log', 
            'created_by', 'created_by_details', 'created_at'
        ]
        read_only_fields = [
            'document', 'version_number', 'file_url', 'file_name', 'file_size',
            'file_type', 'created_by', 'created_at'
        ]

class DocumentSerializer(serializers.ModelSerializer):
    created_by_details = UserSerializer(source='created_by', read_only=True)
    latest_version = DocumentVersionSerializer(read_only=True)
    can_manage = serializers.SerializerMethodField()

    def get_can_manage(self, document):
        request = self.context.get('request')
        return bool(request and (document.created_by_id == request.user.pk or request.user.is_admin))
    folder_name = serializers.ReadOnlyField(source='folder.name')

    class Meta:
        model = Document
        fields = [
            'id', 'organization', 'folder', 'folder_name', 'title', 
            'description', 'is_public', 'created_by', 'created_by_details', 
            'latest_version', 'created_at', 'updated_at', 'can_manage'
        ]
        read_only_fields = ['organization', 'created_by', 'latest_version', 'created_at', 'updated_at']

    def validate_folder(self, folder):
        request = self.context.get('request')
        if request and folder and folder.organization_id != request.user.organization_id:
            raise serializers.ValidationError(
                'The folder must belong to your organization.'
            )
        return folder
