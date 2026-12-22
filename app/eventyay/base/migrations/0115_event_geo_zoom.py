
import django.core.validators
from django.contrib.postgres.operations import AddConstraintNotValid, ValidateConstraint
from django.db import migrations, models


class Migration(migrations.Migration):
    atomic = False

    dependencies = [
        ('base', '0114_shorttoken_kiosk_token_id'),
    ]

    operations = [
        migrations.AddField(
            model_name='event',
            name='geo_zoom',
            field=models.PositiveSmallIntegerField(
                blank=True,
                help_text='Initial zoom level of the map shown on the public event page.',
                null=True,
                validators=[
                    django.core.validators.MinValueValidator(0),
                    django.core.validators.MaxValueValidator(18),
                ],
                verbose_name='Map zoom level',
            ),
        ),
        AddConstraintNotValid(
            model_name='event',
            constraint=models.CheckConstraint(
                condition=models.Q(('geo_zoom__isnull', True), ('geo_zoom__lte', 18), _connector='OR'),
                name='event_geo_zoom_lte_max',
            ),
        ),
        ValidateConstraint(
            model_name='event',
            name='event_geo_zoom_lte_max',
        ),
    ]
