from itertools import batched

from django.db import migrations, models
from django_scopes import scopes_disabled


HISTORICAL_ORGA_NOTICE_SUBJECTS = (
    'News from your content system',
    'أخبار من نظام المحتوى الخاص بك',
    'Новини от Вашата система за съдържание',
    'Novinky ze systému správy obsahu',
    'Nachricht von deinem Vortrags-System',
    'Nachricht von Ihrem Vortrags-System',
    'Ειδήσεις από το σύστημα περιεχομένου σας',
    'Noticias de su sistema de contenido',
    'اخبار از سیستم محتوای شما',
    'Actualité de votre gestionnaire de contenus',
    'Notizie dal sistema di contenuti',
    'コンテンツシステムからのニュース',
    '콘텐츠 시스템의 소식',
    'Nieuws van je content systeem',
    'Aktualności z twojego systemu treści',
    'Novidades do seu sistema de conteúdo',
    'Notícias do seu sistema de conteúdo',
    'Nyheter från ditt inehållssystem',
    'Tin tức từ hệ thống nội dung',
    '来自您内容系统的新闻',
    '從您的內容系統來的新聞',
)


def backfill_system_notices(apps, schema_editor):
    QueuedMail = apps.get_model('base', 'QueuedMail')
    ActivityLog = apps.get_model('base', 'ActivityLog')
    LogEntry = apps.get_model('base', 'LogEntry')
    ContentType = apps.get_model('contenttypes', 'ContentType')

    mail_actions = (
        'eventyay.mail.create',
        'eventyay.mail.update',
        'eventyay.mail.sent',
    )

    with scopes_disabled():
        candidate_pks = QueuedMail.objects.filter(
            template__isnull=True,
            to_users__isnull=True,
            submissions__isnull=True,
            locale__isnull=False,
            scheduled_at__isnull=False,
            reply_to__isnull=True,
            cc__isnull=True,
            bcc__isnull=True,
            subject__in=HISTORICAL_ORGA_NOTICE_SUBJECTS,
        ).values_list('pk', flat=True)
        queued_mail_ct = ContentType.objects.filter(app_label='base', model='queuedmail').first()
        for chunk in batched(candidate_pks.iterator(chunk_size=1000), 1000):
            user_mail_pks = set()
            if queued_mail_ct is not None:
                user_mail_pks.update(
                    ActivityLog.objects.filter(
                        content_type=queued_mail_ct,
                        person__isnull=False,
                        action_type__in=mail_actions,
                        object_id__in=chunk,
                    ).values_list('object_id', flat=True)
                )
                for obj_id in LogEntry.objects.filter(
                    content_type=queued_mail_ct,
                    user__isnull=False,
                    action_type__in=mail_actions,
                    object_id__in=chunk,
                ).values_list('object_id', flat=True):
                    if isinstance(obj_id, int):
                        user_mail_pks.add(obj_id)

            notice_pks = [pk for pk in chunk if pk not in user_mail_pks]
            if notice_pks:
                QueuedMail.objects.filter(pk__in=notice_pks).update(is_system_notice=True)


class Migration(migrations.Migration):

    dependencies = [
        ('base', '0106_speakerprofile_display_name_photo'),
    ]

    operations = [
        migrations.AddField(
            model_name='queuedmail',
            name='is_system_notice',
            field=models.BooleanField(db_default=False, default=False),
        ),
        migrations.RunPython(backfill_system_notices, reverse_code=migrations.RunPython.noop),
    ]
