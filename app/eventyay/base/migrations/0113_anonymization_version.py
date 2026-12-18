from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ('base', '0112_other_question_options'),
    ]

    operations = [
        migrations.AddField(
            model_name='order',
            name='anonymization_version',
            field=models.PositiveSmallIntegerField(default=0),
        ),
        migrations.AddField(
            model_name='eventanonymizationrun',
            name='records_version',
            field=models.PositiveSmallIntegerField(default=0),
        ),
    ]
