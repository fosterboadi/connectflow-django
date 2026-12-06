import math
import re
from datetime import datetime

from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.validators import validate_email
from rest_framework.exceptions import ValidationError

from .models import FormField


def validate_response_fields(fields, answers):
    if not isinstance(answers, dict):
        raise ValidationError({'answers': 'Submit an object keyed by form field ID.'})
    by_id = {str(field.pk): field for field in fields}
    if answers.keys() - by_id.keys():
        raise ValidationError({'answers': 'A field does not belong to this form.'})

    def visible(field, visited):
        if not field.show_if_field_id:
            return True
        parent_id = str(field.show_if_field_id)
        if parent_id in visited or parent_id not in by_id or not visible(by_id[parent_id], visited | {parent_id}):
            return False
        selected = answers.get(parent_id)
        return field.show_if_value in selected if isinstance(selected, list) else selected == field.show_if_value

    errors, cleaned = {}, {}
    field_type = FormField.FieldType
    for key, field in by_id.items():
        if field.field_type == field_type.SECTION or not visible(field, {key}):
            continue
        if field.field_type == field_type.FILE and field.is_required:
            errors[key] = f'{field.label} requires a file. Native form file upload is unavailable.'
            continue
        value = answers.get(key)
        if isinstance(value, str):
            value = value.strip()
        if value in (None, '', []):
            if field.is_required:
                errors[key] = f'{field.label} is required.'
            continue
        try:
            if field.field_type == field_type.CHECKBOXES:
                if not isinstance(value, list) or any(not isinstance(item, str) or item not in field.options for item in value):
                    raise ValueError
                cleaned[key] = list(dict.fromkeys(value))
                continue
            if not isinstance(value, str) or len(value) > (field.max_length or 10000):
                raise ValueError
            if field.field_type in (field_type.MULTIPLE_CHOICE, field_type.DROPDOWN) and value not in field.options:
                raise ValueError
            if field.field_type in (field_type.NUMBER, field_type.RATING, field_type.SCALE):
                number = float(value)
                if not math.isfinite(number):
                    raise ValueError
                if field.min_value is not None and number < field.min_value:
                    raise ValueError
                if field.max_value is not None and number > field.max_value:
                    raise ValueError
                if field.field_type == field_type.RATING and (not number.is_integer() or not 1 <= number <= 5):
                    raise ValueError
            if field.field_type == field_type.EMAIL:
                validate_email(value)
            if field.field_type == field_type.DATE:
                datetime.strptime(value, '%Y-%m-%d')
            if field.field_type == field_type.TIME:
                datetime.strptime(value, '%H:%M')
            if field.field_type == field_type.FILE or (field.pattern and not re.fullmatch(field.pattern, value)):
                raise ValueError
            cleaned[key] = value
        except (ValueError, DjangoValidationError, re.error):
            errors[key] = f'Enter a valid value for {field.label}.'
    if errors:
        raise ValidationError({'answers': errors})
    return cleaned
