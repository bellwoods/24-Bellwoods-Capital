# Joins the two 0013 migrations: 24's quest share details and team 7's shared journeys.

from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('inbox', '0013_message_share_details'),
        ('inbox', '0013_message_shared_journey'),
    ]

    operations = []
