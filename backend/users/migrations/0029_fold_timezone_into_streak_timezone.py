# 24 and team 7 each added a timezone to UserMeta: 24's `timezone` (for streak reminders)
# and team 7's `streak_timezone` (for streaks). The merged app keeps only streak_timezone,
# so copy each user's saved timezone into it before removing the old field.

import pytz
from django.db import migrations


def copy_timezone(apps, schema_editor):
    UserMeta = apps.get_model('users', 'UserMeta')
    for meta in UserMeta.objects.exclude(timezone='').only('pk', 'timezone').iterator():
        if meta.timezone in pytz.all_timezones_set:
            UserMeta.objects.filter(pk=meta.pk).update(streak_timezone=meta.timezone)


def copy_timezone_back(apps, schema_editor):
    UserMeta = apps.get_model('users', 'UserMeta')
    for meta in UserMeta.objects.only('pk', 'streak_timezone').iterator():
        UserMeta.objects.filter(pk=meta.pk).update(timezone=meta.streak_timezone)


class Migration(migrations.Migration):

    dependencies = [
        ('users', '0028_merge_team7'),
    ]

    operations = [
        migrations.RunPython(copy_timezone, copy_timezone_back),
        migrations.RemoveField(
            model_name='usermeta',
            name='timezone',
        ),
    ]
