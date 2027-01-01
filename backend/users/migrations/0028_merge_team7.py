# Joins 24's users migrations (up to profile visibility) with team 7's
# (streak timezone and unique email).

from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('users', '0027_usermeta_profile_visibility'),
        ('users', '0022_auto_20261023_0346'),
    ]

    operations = []
