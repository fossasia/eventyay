from django.contrib.postgres.indexes import GinIndex, OpClass
from django.contrib.postgres.operations import AddIndexConcurrently
from django.db import migrations
from django.db.models.functions import Upper


class Migration(migrations.Migration):
    atomic = False

    dependencies = [
        ('base', '0093_team_can_view_event_info'),
    ]

    operations = [
        AddIndexConcurrently(
            model_name='order',
            index=GinIndex(
                OpClass(Upper('email'), name='gin_trgm_ops'),
                name='order_email_trgm',
            ),
        ),
    ]
