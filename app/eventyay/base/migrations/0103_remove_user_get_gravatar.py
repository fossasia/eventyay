from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('base', '0102_submitteraccesscode_tracks_submission_types'),
    ]

    operations = [
        migrations.RemoveField(
            model_name='user',
            name='get_gravatar',
        ),
    ]
