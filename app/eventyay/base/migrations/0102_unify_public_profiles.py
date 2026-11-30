import hashlib

from django.db import migrations
from django.db.models import F


def _encode_email(email: str) -> str:
    return hashlib.sha256(email.encode()).hexdigest()[:7].upper()


def forwards(apps, schema_editor):
    User = apps.get_model('base', 'User')
    AuditLog = apps.get_model('base', 'AuditLog')
    allowed_keys = {'display_name', 'avatar', 'greeted'}

    platform_users = (
        User.objects.filter(event__isnull=True, deleted=False)
        .exclude(email__isnull=True)
        .exclude(email='')
        .iterator()
    )
    for platform_user in platform_users:
        uid = _encode_email(platform_user.email)
        video_rows = list(
            User.objects.filter(
                event_id__isnull=False,
                deleted=False,
                token_id__in=(uid, f'{uid}:orga'),
            ).order_by(F('last_login').desc(nulls_last=True), '-id')
        )
        if not video_rows:
            continue

        current = dict(platform_user.profile or {}) if isinstance(platform_user.profile, dict) else {}
        seen_values = {}
        merged = {}
        any_public = False

        for row in video_rows:
            if row.show_publicly:
                any_public = True
            row_profile = row.profile if isinstance(row.profile, dict) else {}
            for key, value in row_profile.items():
                if key not in allowed_keys or value in (None, '', {}):
                    continue
                if key not in merged:
                    merged[key] = value
                seen_values.setdefault(key, []).append({'event_id': str(row.event_id), 'value': value})

        conflicts = {}
        changed = False
        for key, value in merged.items():
            distinct = []
            for entry in seen_values[key]:
                if entry['value'] not in distinct:
                    distinct.append(entry['value'])
            if key in current and current[key] not in (None, '', {}):
                if any(v != current[key] for v in distinct):
                    conflicts[key] = {'kept': current[key], 'per_event': seen_values[key]}
            else:
                current[key] = value
                changed = True
                if len(distinct) > 1:
                    conflicts[key] = {'kept': value, 'per_event': seen_values[key]}

        update_fields = []
        if changed:
            platform_user.profile = current
            update_fields.append('profile')
        if not platform_user.show_publicly and any_public:
            platform_user.show_publicly = True
            update_fields.append('show_publicly')
        if update_fields:
            platform_user.save(update_fields=update_fields)

        if conflicts:
            first_event_id = video_rows[0].event_id
            AuditLog.objects.create(
                event_id=first_event_id,
                user=platform_user,
                type='auth.user.profile.migrated',
                data={'object': str(platform_user.pk), 'conflicts': conflicts},
            )


class Migration(migrations.Migration):

    dependencies = [
        ('base', '0101_remove_loungemeshaccesstoken_base_lounge_token_82a916_idx_and_more'),
    ]

    operations = [
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]
