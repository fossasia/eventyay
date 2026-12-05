from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ('base', '0101_remove_loungemeshaccesstoken_base_lounge_token_82a916_idx_and_more'),
    ]

    operations = [
        migrations.AddField(
            model_name='queuedmail',
            name='outbox_body',
            field=models.JSONField(blank=True, editable=False, null=True),
        ),
    ]
