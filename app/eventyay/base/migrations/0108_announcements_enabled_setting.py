# Generated manually for data migration

from django.db import migrations


def move_flag_to_settings(apps, schema_editor):
    Event = apps.get_model('base', 'Event')
    Event_SettingsStore = apps.get_model('base', 'Event_SettingsStore')

    for event in Event.objects.filter(config__live_features__has_key='announcements'):
        live_features = event.config['live_features']
        # The old check was bool(...), so keep any truthy value enabled.
        if live_features.pop('announcements'):
            # Hierarkey stores boolean True as string 'True'
            Event_SettingsStore.objects.update_or_create(
                object=event,
                key='announcements_enabled',
                defaults={'value': 'True'},
            )
        event.save(update_fields=['config'])


def move_flag_back_to_config(apps, schema_editor):
    Event = apps.get_model('base', 'Event')
    Event_SettingsStore = apps.get_model('base', 'Event_SettingsStore')

    stored = Event_SettingsStore.objects.filter(key='announcements_enabled')
    for setting in stored:
        event = Event.objects.get(pk=setting.object_id)
        config = event.config or {}
        # Write False as well, so it still overrides a stale True left in the config.
        config.setdefault('live_features', {})['announcements'] = setting.value == 'True'
        event.config = config
        event.save(update_fields=['config'])
    stored.delete()


class Migration(migrations.Migration):
    dependencies = [
        ('base', '0107_queuedmail_outbox_body'),
    ]

    operations = [
        migrations.RunPython(move_flag_to_settings, reverse_code=move_flag_back_to_config),
    ]
