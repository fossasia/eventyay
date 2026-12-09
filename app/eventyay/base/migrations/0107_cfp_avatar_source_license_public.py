from django.db import migrations
from django_scopes import scopes_disabled

PHOTO_CREDIT_FIELDS = ('avatar_source', 'avatar_license')


def make_photo_credit_public(apps, schema_editor):
    """Speaker photo source/license had no public toggle before, so the stored
    ``public: False`` was never an organizer's choice; switch it to the new default."""
    CfP = apps.get_model('base', 'CfP')
    with scopes_disabled():
        for cfp in CfP.objects.all().only('pk', 'fields').iterator():
            fields = cfp.fields or {}
            changed = False
            for key in PHOTO_CREDIT_FIELDS:
                config = fields.get(key)
                if isinstance(config, dict) and config.get('public') is not True:
                    config['public'] = True
                    changed = True
            if changed:
                cfp.fields = fields
                cfp.save(update_fields=['fields'])


class Migration(migrations.Migration):
    dependencies = [
        ('base', '0106_speakerprofile_display_name_photo'),
    ]

    operations = [
        migrations.RunPython(make_photo_credit_public, migrations.RunPython.noop),
    ]
