# Generated manually for data migration

from django.db import migrations


def move_flag_to_settings(apps, schema_editor):
    Event = apps.get_model('base', 'Event')
    Event_SettingsStore = apps.get_model('base', 'Event_SettingsStore')

    for event in Event.objects.filter(config__live_features__has_key='announcements'):
        live_features = event.config['live_features']
        if live_features.pop('announcements') is True:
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
    for event in Event.objects.filter(pk__in=stored.filter(value='True').values('object_id')):
        config = event.config or {}
        config.setdefault('live_features', {})['announcements'] = True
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
