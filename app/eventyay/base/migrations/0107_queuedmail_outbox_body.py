from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ('base', '0106_speakerprofile_display_name_photo'),
    ]

    operations = [
        migrations.AddField(
            model_name='queuedmail',
            name='outbox_body',
            field=models.JSONField(blank=True, editable=False, null=True),
        ),
    ]
