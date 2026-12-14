# Generated manually for issue #7808

from django.db import migrations, models


def copy_fk_to_m2m(apps, schema_editor):
    SubmitterAccessCode = apps.get_model('base', 'SubmitterAccessCode')
    for code in SubmitterAccessCode.objects.all().iterator():
        if code.track_id:
            code.tracks.add(code.track_id)
        if code.submission_type_id:
            code.submission_types.add(code.submission_type_id)


def copy_m2m_to_fk(apps, schema_editor):
    SubmitterAccessCode = apps.get_model('base', 'SubmitterAccessCode')
    for code in SubmitterAccessCode.objects.all().iterator():
        first_track = code.tracks.order_by('pk').first()
        code.track_id = first_track.pk if first_track else None
        first_type = code.submission_types.order_by('pk').first()
        code.submission_type_id = first_type.pk if first_type else None
        code.save(update_fields=['track_id', 'submission_type_id'])


class Migration(migrations.Migration):
    dependencies = [
        ('base', '0101_remove_loungemeshaccesstoken_base_lounge_token_82a916_idx_and_more'),
    ]

    operations = [
        migrations.AddField(
            model_name='submitteraccesscode',
            name='tracks',
            field=models.ManyToManyField(
                blank=True,
                help_text='You can restrict the access code to one or more tracks, or leave it empty for all tracks.',
                related_name='submitter_access_codes',
                to='base.track',
                verbose_name='Tracks',
            ),
        ),
        migrations.AddField(
            model_name='submitteraccesscode',
            name='submission_types',
            field=models.ManyToManyField(
                blank=True,
                help_text=(
                    'You can restrict the access code to one or more session types, '
                    'or leave it empty for all session types.'
                ),
                related_name='submitter_access_codes',
                to='base.submissiontype',
                verbose_name='Session types',
            ),
        ),
        migrations.RunPython(copy_fk_to_m2m, copy_m2m_to_fk),
        migrations.RemoveField(
            model_name='submitteraccesscode',
            name='track',
        ),
        migrations.RemoveField(
            model_name='submitteraccesscode',
            name='submission_type',
        ),
    ]
