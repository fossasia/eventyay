import django.core.validators
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ('base', '0112_other_question_options'),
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
        migrations.AddConstraint(
            model_name='event',
            constraint=models.CheckConstraint(
                condition=models.Q(('geo_zoom__isnull', True), ('geo_zoom__lte', 18), _connector='OR'),
                name='event_geo_zoom_lte_max',
            ),
        ),
    ]
