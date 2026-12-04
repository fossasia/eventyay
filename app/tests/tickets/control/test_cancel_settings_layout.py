import datetime

from django.test import override_settings
from django.urls import reverse
from django_scopes import scopes_disabled

from eventyay.base.models import Event, Organizer, Team, User
from tests.tickets.base import SoupTest


@override_settings(SITE_URL='https://testserver')
class CancellationSettingsLayoutTest(SoupTest):
    @scopes_disabled()
    def setUp(self):
        super().setUp()
        self.user = User.objects.create_user('dummy@dummy.dummy', 'dummy')
        self.organizer = Organizer.objects.create(name='CCC', slug='ccc')
        self.event = Event.objects.create(
            organizer=self.organizer,
            name='30C3',
            slug='30c3',
            date_from=datetime.datetime(2026, 12, 26, tzinfo=datetime.timezone.utc),
            plugins='eventyay.plugins.banktransfer,tests.tickets.testdummy',
            has_subevents=True,
        )
        team = Team.objects.create(
            organizer=self.organizer,
            can_change_event_settings=True,
            can_change_items=True,
        )
        team.members.add(self.user)
        team.limit_events.add(self.event)
        self.client.force_login(self.user)

    def _assert_reldatetime_widget_dom(self, container, input_prefix):
        widgets = container.select('.reldatetime')
        assert widgets, f'Expected .reldatetime widget inside {input_prefix}'
        for widget in widgets:
            radios = widget.select('.radio')
            assert radios, 'Expected .radio options inside .reldatetime'
            controls = widget.select('.reldatetime-controls')
            assert controls, 'Expected .reldatetime-controls wrapper inside .reldatetime'
            inline_groups = widget.select('.reldatetime-inline-group')
            assert inline_groups, 'Expected .reldatetime-inline-group inside .reldatetime'
            text_spans = widget.select('.reldatetime-text')
            assert text_spans, 'Expected .reldatetime-text spans inside .reldatetime'

    def test_cancel_settings_tabs_and_dom_structure(self):
        url = reverse(
            'control:event.settings.cancel',
            kwargs={'organizer': self.organizer.slug, 'event': self.event.slug},
        )
        doc = self.get_doc(url)

        # Static assets from both PR and upstream/dev must be present
        head_html = str(doc.select_one('head'))
        assert 'pretixcontrol/css/cancel-settings.css' in head_html
        assert 'pretixcontrol/css/settings-mobile.css' in head_html
        assert 'pretixcontrol/js/refund-settings.js' in head_html
        assert 'pretixcontrol/js/ui/tabs.js' in str(doc)

        # Form and direct-child .tabbed-form structure expected by tabs.js and cancel-settings.css
        form = doc.select_one('form.form-horizontal.cancel-settings-form')
        assert form is not None
        direct_tabbed = [c for c in form.find_all('div', recursive=False) if 'tabbed-form' in c.get('class', [])]
        assert len(direct_tabbed) == 1
        tabbed_form = direct_tabbed[0]

        fieldsets = tabbed_form.find_all('fieldset', recursive=False)
        assert len(fieldsets) == 3

        legends = [fs.find('legend').get_text(strip=True) for fs in fieldsets]
        assert legends == ['Unpaid or free orders', 'Paid orders', 'Order changes']

        # Tab 1: Unpaid or free orders
        unpaid_tab = fieldsets[0]
        assert unpaid_tab.select_one('#id_cancel_allow_user') is not None
        assert unpaid_tab.select_one('[name^="cancel_allow_user_until"]') is not None
        self._assert_reldatetime_widget_dom(unpaid_tab, 'cancel_allow_user_until')

        # Tab 2: Paid orders (including upstream refund method fields)
        paid_tab = fieldsets[1]
        for field_id in (
            '#id_cancel_allow_user_paid',
            '#id_cancel_allow_user_paid_require_approval',
            '#id_cancel_allow_user_paid_keep',
            '#id_cancel_allow_user_paid_keep_percentage',
            '#id_cancel_allow_user_paid_keep_fees',
            '#id_cancel_allow_user_paid_adjust_fees',
            '#id_cancel_allow_user_paid_adjust_fees_explanation',
            '#id_cancel_allow_user_paid_adjust_fees_step',
            '#id_cancel_allow_user_paid_refund_as_giftcard',
            '#select-all-refund-methods',
        ):
            assert paid_tab.select_one(field_id) is not None, f'Missing {field_id} in Paid orders tab'
        assert paid_tab.select_one('[name^="cancel_allow_user_paid_until"]') is not None
        assert paid_tab.select_one('[name="refund_original_method"]') is not None
        assert paid_tab.select_one('[name="refund_specific_methods"]') is not None
        assert paid_tab.select_one('[name="refund_methods"]') is not None
        self._assert_reldatetime_widget_dom(paid_tab, 'cancel_allow_user_paid_until')

        # Tab 3: Order changes
        changes_tab = fieldsets[2]
        assert changes_tab.select_one('[name="change_allow_user_price"]') is not None
        assert changes_tab.select_one('[name^="change_allow_user_until"]') is not None
        self._assert_reldatetime_widget_dom(changes_tab, 'change_allow_user_until')

        # Save section inside .cancel-settings-form
        submit_group = form.select_one('.form-group.submit-group')
        assert submit_group is not None
        assert submit_group.select_one('button.btn-save[type="submit"]') is not None

    def test_event_general_settings_order_modification_reldatetime(self):
        url = reverse(
            'control:event.settings',
            kwargs={'organizer': self.organizer.slug, 'event': self.event.slug},
        )
        doc = self.get_doc(url)
        mod_field = doc.select_one('[name^="settings-last_order_modification_date"]')
        assert mod_field is not None
        reldatetime = mod_field.find_parent(class_='reldatetime')
        assert reldatetime is not None
        assert reldatetime.select_one('.reldatetime-controls') is not None
        assert reldatetime.select_one('.reldatetime-inline-group') is not None
        assert reldatetime.select_one('.reldatetime-text') is not None

    def test_subevent_bulk_add_timeline_reldatetime(self):
        url = reverse(
            'control:event.subevents.bulk',
            kwargs={'organizer': self.organizer.slug, 'event': self.event.slug},
        )
        doc = self.get_doc(url)
        for field_name in ('rel_presale_start', 'rel_presale_end'):
            field = doc.select_one(f'[name^="{field_name}"]')
            assert field is not None, f'Missing {field_name} in subevent bulk add'
            reldatetime = field.find_parent(class_='reldatetime')
            assert reldatetime is not None
            assert reldatetime.select_one('.reldatetime-controls') is not None
            assert reldatetime.select_one('.reldatetime-inline-group') is not None
            assert reldatetime.select_one('.reldatetime-text') is not None
