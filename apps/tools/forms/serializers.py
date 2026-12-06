from rest_framework import serializers
from .models import Form, FormField, FormResponse
from apps.accounts.serializers import UserSerializer

class FormFieldSerializer(serializers.ModelSerializer):
    class Meta:
        model = FormField
        fields = [
            'id', 'form', 'label', 'field_type', 'is_required', 'placeholder',
            'help_text', 'options', 'min_value', 'max_value', 
            'max_length', 'pattern', 'show_if_field', 'show_if_value', 'order'
        ]

    def validate_form(self, form):
        if self.instance and form.pk != self.instance.form_id:
            raise serializers.ValidationError('A field cannot be moved to another form.')
        request = self.context.get('request')
        if request and form.organization_id != request.user.organization_id:
            raise serializers.ValidationError(
                'You cannot add a field to a form from another organization.'
            )
        return form

    def validate(self, attrs):
        current = self.instance
        form = attrs.get('form', current.form if current else None)
        parent = attrs.get('show_if_field', current.show_if_field if current else None)
        visited = {current.pk} if current else set()
        while parent is not None:
            if not form or parent.form_id != form.pk or parent.pk in visited:
                raise serializers.ValidationError({'show_if_field': 'Choose a field from this form without creating a cycle.'})
            visited.add(parent.pk)
            parent = parent.show_if_field

        kind = attrs.get('field_type', current.field_type if current else None)
        options = attrs.get('options', current.options if current else [])
        if kind in (FormField.FieldType.DROPDOWN, FormField.FieldType.CHECKBOXES, FormField.FieldType.MULTIPLE_CHOICE):
            if not isinstance(options, list) or not options or any(not isinstance(option, str) or not option.strip() for option in options):
                raise serializers.ValidationError({'options': 'Provide at least one nonempty text choice.'})
        return attrs


class FormSerializer(serializers.ModelSerializer):
    fields = FormFieldSerializer(many=True, read_only=True)
    creator_details = UserSerializer(source='created_by', read_only=True)
    response_count = serializers.ReadOnlyField()
    is_accepting_responses = serializers.ReadOnlyField()
    can_review = serializers.SerializerMethodField()

    def get_can_review(self, form):
        request = self.context.get('request')
        return bool(request and (request.user.pk == form.created_by_id or request.user.is_superuser))

    class Meta:
        model = Form
        fields = [
            'id', 'organization', 'title', 'description', 'form_type', 
            'share_link', 'is_public', 'allow_anonymous', 'require_login', 
            'is_active', 'accepts_responses', 'max_responses', 'closes_at', 
            'send_email_on_submit', 'notification_emails', 'created_by', 
            'creator_details', 'fields', 'response_count', 'is_accepting_responses', 'can_review', 'created_at'
        ]
        read_only_fields = ['organization', 'created_by', 'share_link', 'created_at']

class FormResponseSerializer(serializers.ModelSerializer):
    user_details = UserSerializer(source='user', read_only=True)
    respondent_name = serializers.ReadOnlyField()

    class Meta:
        model = FormResponse
        fields = [
            'id', 'form', 'user', 'user_details', 'is_anonymous', 
            'respondent_email', 'answers', 'submitted_at', 'respondent_name'
        ]
        read_only_fields = ['user', 'is_anonymous', 'submitted_at']

    def to_representation(self, instance):
        data = super().to_representation(instance)
        if instance.is_anonymous:
            data.update(user=None, user_details=None, respondent_email='')
        return data

    def validate_form(self, form):
        request = self.context.get('request')
        if request and form.organization_id != request.user.organization_id:
            raise serializers.ValidationError(
                'You cannot submit a form from another organization.'
            )
        return form
