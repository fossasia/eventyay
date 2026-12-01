from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('base', '0101_remove_loungemeshaccesstoken_base_lounge_token_82a916_idx_and_more'),
    ]

    operations = [
        migrations.RemoveField(
            model_name='user',
            name='get_gravatar',
        ),
    ]
