from django.db import migrations


class Migration(migrations.Migration):
    """Join the two migrations that were both numbered 0104.

    ``0104_order_email_trigram_index`` and ``0104_remove_user_get_gravatar``
    were merged in parallel, which left two leaf nodes in the graph.
    """

    dependencies = [
        ('base', '0104_order_email_trigram_index'),
        ('base', '0105_speakerprofile_display_name_photo'),
    ]

    operations = []
