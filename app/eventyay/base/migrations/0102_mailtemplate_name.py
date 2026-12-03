from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('base', '0101_remove_loungemeshaccesstoken_base_lounge_token_82a916_idx_and_more'),
    ]

    operations = [
        migrations.AddField(
            model_name='mailtemplate',
            name='name',
            field=models.CharField(
                blank=True,
                default='',
                help_text='Only visible to organizers. Not sent in the email.',
                max_length=200,
                verbose_name='Name',
            ),
        ),
    ]
