from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ('base', '0104_merge_mailtemplate_and_outbox'),
        ('base', '0104_order_email_trigram_index'),
    ]

    operations = []
