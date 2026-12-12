from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ('base', '0108_question_remove_identifier_hidden_help_text'),
    ]

    operations = [
        migrations.AddField(
            model_name='queuedmail',
            name='is_system_notice',
            field=models.BooleanField(
                db_default=False,
                default=False,
                help_text='Organizer system notices are stored and delivered but hidden from Sent and Outbox.',
                verbose_name='System notice',
            ),
        ),
        migrations.AlterField(
            model_name='mailtemplate',
            name='role',
            field=models.CharField(
                choices=[
                    ('submission.new', 'Acknowledge proposal submission'),
                    ('submission.new.internal', 'New proposal (organiser notification)'),
                    ('submission.withdrawn', 'Talk withdrawn (organiser notification)'),
                    ('submission.state.accepted', 'Proposal accepted'),
                    ('submission.state.rejected', 'Proposal rejected'),
                    ('speaker.invite', 'Add a speaker to a proposal (new account)'),
                    ('speaker.invite.existing', 'Add a speaker to a proposal (existing account)'),
                    ('question.reminder', 'Custom fields reminder'),
                    ('schedule.new', 'New schedule published'),
                    ('speaker.voucher', 'Speaker voucher'),
                    ('event.created', 'Event created (organiser notification)'),
                    ('event.cfp.closed', 'CfP closed (organiser notification)'),
                    ('event.over', 'Event over (organiser notification)'),
                ],
                default=None,
                editable=False,
                max_length=30,
                null=True,
            ),
        ),
    ]
