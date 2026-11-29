from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ('base', '0099_event_data_retention'),
    ]

    operations = [
        migrations.AddField(
            model_name='eventdataretention',
            name='postponed_days',
            field=models.PositiveIntegerField(default=0),
        ),
    ]
