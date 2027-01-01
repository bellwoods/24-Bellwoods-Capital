# Joins the two 0007 migrations: 24's streak reminders and team 7's skipped quest state.

from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('progress', '0007_streakreminder'),
        ('progress', '0007_progress_skipped_state'),
    ]

    operations = []
