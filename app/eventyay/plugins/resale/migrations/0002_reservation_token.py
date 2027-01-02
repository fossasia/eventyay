from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('resale', '0001_initial')]

    operations = [
        migrations.AddField(
            model_name='resalelisting',
            name='reservation_token',
            field=models.CharField(blank=True, default='', max_length=32),
        ),
    ]
