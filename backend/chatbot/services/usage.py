"""Shared, PostgreSQL-backed controls for every paid text-generation path."""

import math
from datetime import timedelta, timezone as datetime_timezone

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import APIException, Throttled

from chatbot.models import AIUsage


class AIGenerationFailed(APIException):
    status_code = 503

    def __init__(self):
        super().__init__()
        self.detail = {'error': 'Unable to generate quests right now. Please try again later.'}


class AIUsageExceeded(Throttled):
    def __init__(self, code, wait):
        wait = max(1, math.ceil(wait))
        reason = 'Daily AI quota reached' if code == 'daily_quota_exceeded' else 'Too many AI requests'
        message = '{}. Try again in {} seconds.'.format(reason, wait)
        super().__init__(wait=wait)
        self.detail = {'error': message, 'code': code, 'retry_after': wait}


@transaction.atomic
def reserve_usage(user, scope):
    # Lock a row that exists even on the first request. All workers must finish
    # counting and reserving before another request for this user can do so.
    get_user_model().objects.select_for_update().get(pk=user.pk)
    now = timezone.now().astimezone(datetime_timezone.utc)
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    limits = settings.AI_USAGE_LIMITS[scope]
    window_start = now - timedelta(seconds=limits['window_seconds'])
    usage = AIUsage.objects.filter(user=user, scope=scope)
    daily_count = usage.filter(created_at__gte=day_start).count()
    recent = list(usage.filter(created_at__gt=window_start).order_by('created_at')
                  .values_list('created_at', flat=True))
    waits = []
    if daily_count >= limits['daily']:
        waits.append(('daily_quota_exceeded', (day_start + timedelta(days=1) - now).total_seconds()))
    if len(recent) >= limits['burst']:
        # Also works if an administrator lowers the limit while traffic is active.
        available_at = recent[-limits['burst']] + timedelta(seconds=limits['window_seconds'])
        waits.append(('rate_limit_exceeded', (available_at - now).total_seconds()))
    if waits:
        code, wait = max(waits, key=lambda item: item[1])
        raise AIUsageExceeded(code, wait)
    usage.filter(created_at__lt=min(day_start, window_start)).delete()
    AIUsage.objects.create(user=user, scope=scope, created_at=now)


def bounded_text(text, max_bytes):
    """UTF-8 bytes give a conservative bound on model input size for any language."""
    return text.encode('utf-8')[:max_bytes].decode('utf-8', errors='ignore')
