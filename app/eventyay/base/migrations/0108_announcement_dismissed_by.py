from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('base', '0107_queuedmail_outbox_body')]

    operations = [
        migrations.AddField(
            model_name='announcement',
            name='dismissed_by',
            field=models.ManyToManyField(blank=True, related_name='+', to='base.user'),
        ),
    ]
