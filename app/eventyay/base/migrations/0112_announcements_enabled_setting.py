# Generated manually for data migration

from django.core.cache import cache
from django.db import migrations, transaction


def clear_settings_cache(event_pk):
    # Rows are written directly, so drop hierarkey's cached settings for the event
    # (see HierarkeyProxy._cache_key) or the old values stay visible for up to 30 minutes.
    # Do it after commit, like hierarkey does for normal writes: a request that reads the
    # event before the migration commits would otherwise cache the old settings again.
    transaction.on_commit(lambda: cache.delete(f'hierarkey_event_{event_pk}'))


def copy_flag_to_settings(apps, schema_editor):
    Event = apps.get_model('base', 'Event')
    Event_SettingsStore = apps.get_model('base', 'Event_SettingsStore')

    # The old key stays in the config: websocket workers that still run the old code during a
    # rolling upgrade read it. The new code only reads the setting.
    for event in Event.objects.filter(config__live_features__has_key='announcements'):
        # The old check was bool(...), so keep any truthy value enabled.
        if event.config['live_features']['announcements']:
            # Hierarkey stores boolean True as string 'True'
            Event_SettingsStore.objects.update_or_create(
                object=event,
                key='announcements_enabled',
                defaults={'value': 'True'},
            )
            clear_settings_cache(event.pk)


def move_flag_back_to_config(apps, schema_editor):
    Event = apps.get_model('base', 'Event')
    Event_SettingsStore = apps.get_model('base', 'Event_SettingsStore')

    stored = Event_SettingsStore.objects.filter(key='announcements_enabled')
    for setting in stored:
        event = Event.objects.get(pk=setting.object_id)
        config = event.config or {}
        live_features = config.get('live_features') or {}
        # Write False as well, so it still overrides a stale True left in the config.
        live_features['announcements'] = setting.value == 'True'
        config['live_features'] = live_features
        event.config = config
        event.save(update_fields=['config'])
        clear_settings_cache(event.pk)
    stored.delete()


class Migration(migrations.Migration):
    dependencies = [
        ('base', '0110_user_default_speaker_profile'),
    ]

    operations = [
        migrations.RunPython(copy_flag_to_settings, reverse_code=move_flag_back_to_config),
    ]
