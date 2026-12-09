from django.db import migrations


def make_avatar_attribution_public(apps, schema_editor):
    CfP = apps.get_model('base', 'CfP')
    database = schema_editor.connection.alias
    batch = []

    for cfp in CfP._base_manager.using(database).only('pk', 'fields').iterator(chunk_size=1000):
        changed = False
        for field_name in ('avatar_source', 'avatar_license'):
            field_config = cfp.fields.get(field_name)
            if field_config and field_config.get('public') is False:
                field_config['public'] = True
                changed = True
        if changed:
            batch.append(cfp)
        if len(batch) == 1000:
            CfP._base_manager.using(database).bulk_update(batch, ['fields'], batch_size=1000)
            batch.clear()

    if batch:
        CfP._base_manager.using(database).bulk_update(batch, ['fields'], batch_size=1000)


class Migration(migrations.Migration):

    dependencies = [
        ('base', '0101_remove_loungemeshaccesstoken_base_lounge_token_82a916_idx_and_more'),
    ]

    operations = [
        migrations.RunPython(
            make_avatar_attribution_public,
            reverse_code=migrations.RunPython.noop,
        ),
    ]
