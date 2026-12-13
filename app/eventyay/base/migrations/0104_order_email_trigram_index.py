from django.contrib.postgres.indexes import GinIndex
from django.contrib.postgres.operations import AddIndexConcurrently
from django.db import migrations


class Migration(migrations.Migration):
    atomic = False

    dependencies = [
        ('base', '0103_mailtemplate_internal_name'),
    ]

    operations = [
        AddIndexConcurrently(
            model_name='order',
            index=GinIndex(
                fields=['email'],
                name='order_email_trgm',
                opclasses=['gin_trgm_ops'],
            ),
        ),
    ]
