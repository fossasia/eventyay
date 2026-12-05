from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('base', '0101_remove_loungemeshaccesstoken_base_lounge_token_82a916_idx_and_more'),
    ]

    operations = [
        migrations.AddField(
            model_name='organizerrequestfieldsetting',
            name='label',
            field=models.CharField(blank=True, default='', max_length=200),
        ),
        migrations.AddField(
            model_name='organizerrequestfieldsetting',
            name='help_text',
            field=models.CharField(blank=True, default='', max_length=500),
        ),
    ]
