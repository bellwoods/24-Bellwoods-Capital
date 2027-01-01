import django.core.validators
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('questdata', '0009_auto_20251017_1819'),
    ]

    operations = [
        migrations.AlterField(
            model_name='userquesttypesrelevancyscore',
            name='relevancy_score',
            field=models.FloatField(default=1, validators=[django.core.validators.MinValueValidator(1)]),
        ),
    ]
