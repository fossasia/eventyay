from django.db import migrations, transaction


def make_avatar_attribution_public(apps, schema_editor):
    CfP = apps.get_model('base', 'CfP')
    database = schema_editor.connection.alias

    if schema_editor.connection.vendor == 'postgresql':
        table_name = schema_editor.connection.ops.quote_name(CfP._meta.db_table)
        fields_column = schema_editor.connection.ops.quote_name('fields')
        with schema_editor.connection.cursor() as cursor:
            cursor.execute(
                f"""
            UPDATE {table_name}
            SET {fields_column} = jsonb_set(
                jsonb_set({fields_column}, '{{avatar_source,public}}', 'true'::jsonb, false),
                '{{avatar_license,public}}',
                'true'::jsonb,
                false
            )
            WHERE jsonb_typeof({fields_column}) = 'object'
              AND (
                  {fields_column} #> '{{avatar_source,public}}' = 'false'::jsonb
                  OR {fields_column} #> '{{avatar_license,public}}' = 'false'::jsonb
              )
            """
            )
        return

    with transaction.atomic(using=database):
        batch = []
        cfps = CfP._base_manager.using(database).select_for_update().only('pk', 'fields').iterator(chunk_size=1000)
        for cfp in cfps:
            if not isinstance(cfp.fields, dict):
                continue
            changed = False
            for field_name in ('avatar_source', 'avatar_license'):
                field_config = cfp.fields.get(field_name)
                if isinstance(field_config, dict) and field_config.get('public') is False:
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
        ('base', '0107_queuedmail_outbox_body'),
    ]

    operations = [
        migrations.RunPython(
            make_avatar_attribution_public,
            reverse_code=migrations.RunPython.noop,
        ),
    ]
