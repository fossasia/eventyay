# State-only migration (#8146): the Internal identifier and Hidden field options were removed from
# the order form configuration, so their help texts are gone. No columns or data are changed.

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ('base', '0106_speakerprofile_display_name_photo'),
    ]

    operations = [
        migrations.AlterField(
            model_name='question',
            name='hidden',
            field=models.BooleanField(default=False, verbose_name='Hidden field'),
        ),
        migrations.AlterField(
            model_name='question',
            name='identifier',
            field=models.CharField(max_length=190, verbose_name='Internal identifier'),
        ),
    ]
