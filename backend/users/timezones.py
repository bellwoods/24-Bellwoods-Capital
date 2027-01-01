"""Validation shared by profile storage and registration."""

from django.core.exceptions import ValidationError
from pytz import UnknownTimeZoneError, timezone


def validate_streak_timezone(value):
    try:
        timezone(value)
    except UnknownTimeZoneError:
        raise ValidationError('Enter a valid IANA timezone name.')


def registration_streak_timezone(request):
    name = request.headers.get('X-Timezone') or 'UTC'
    try:
        validate_streak_timezone(name)
    except ValidationError:
        return 'UTC'
    return name
