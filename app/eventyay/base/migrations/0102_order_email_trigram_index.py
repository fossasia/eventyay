from django.contrib.postgres.indexes import GinIndex, OpClass
from django.contrib.postgres.operations import AddIndexConcurrently
from django.db import migrations
from django.db.models.functions import Upper


class Migration(migrations.Migration):
    atomic = False

    dependencies = [
        ('base', '0101_remove_loungemeshaccesstoken_base_lounge_token_82a916_idx_and_more'),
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
