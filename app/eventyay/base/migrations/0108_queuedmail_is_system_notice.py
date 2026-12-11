from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ('base', '0107_queuedmail_outbox_body'),
    ]

    operations = [
        migrations.AddField(
            model_name='queuedmail',
            name='is_system_notice',
            field=models.BooleanField(
                db_default=False,
                default=False,
                help_text='Organizer system notices are stored and delivered but hidden from Sent and Outbox.',
                verbose_name='System notice',
            ),
        ),
    ]