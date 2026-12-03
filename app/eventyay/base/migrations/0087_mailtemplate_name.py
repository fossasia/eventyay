from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('base', '0086_staffsessionauditlog_post_data'),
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
