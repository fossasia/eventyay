from django.contrib.postgres.operations import ValidateConstraint
from django.db import migrations


class Migration(migrations.Migration):
    atomic = False

    dependencies = [
        ('base', '0114_event_geo_zoom'),
    ]

    operations = [
        ValidateConstraint(
            model_name='event',
            name='event_geo_zoom_lte_max',
        ),
    ]
