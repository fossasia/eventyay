from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('base', '0116_event_geo_zoom')]

    operations = [
        migrations.AddField(
            model_name='membership',
            name='joined_by_force',
            field=models.BooleanField(default=None, null=True),
        ),
    ]
