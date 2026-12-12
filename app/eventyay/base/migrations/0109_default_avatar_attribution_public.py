from django.contrib.postgres.fields import ArrayField
from django.db import migrations, transaction
from django.db.models import BooleanField, F, Func, JSONField, Q, TextField, Value


class JSONBSet(Func):
    function = 'jsonb_set'
    output_field = JSONField()


def make_avatar_attribution_public(apps, schema_editor):
    CfP = apps.get_model('base', 'CfP')
    database = schema_editor.connection.alias

    if schema_editor.connection.vendor == 'postgresql':
        CfP._base_manager.using(database).filter(
            Q(fields__avatar_source__public=False) | Q(fields__avatar_license__public=False)
        ).update(
            fields=JSONBSet(
                JSONBSet(
                    F('fields'),
                    Value(['avatar_source', 'public'], output_field=ArrayField(base_field=TextField())),
                    Value(True, output_field=JSONField()),
                    Value(False, output_field=BooleanField()),
                ),
                Value(['avatar_license', 'public'], output_field=ArrayField(base_field=TextField())),
                Value(True, output_field=JSONField()),
                Value(False, output_field=BooleanField()),
            )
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
        ('base', '0108_question_remove_identifier_hidden_help_text'),
    ]

    operations = [
        migrations.RunPython(
            make_avatar_attribution_public,
            reverse_code=migrations.RunPython.noop,
        ),
    ]
