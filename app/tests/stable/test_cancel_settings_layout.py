import pytest
from bs4 import BeautifulSoup
from django.contrib.staticfiles import finders
from django.test import override_settings
from django.urls import reverse
from django_scopes import scopes_disabled


def _assert_reldatetime_widget_dom(container, input_prefix):
    field = container.select_one(f'[name^="{input_prefix}"]')
    assert field is not None, f'Missing {input_prefix} inside container'
    widget = field.find_parent(class_='reldatetime')
    assert widget is not None, f'Expected .reldatetime widget for {input_prefix}'

    radios = widget.select('.radio')
    assert radios, f'Expected .radio options inside .reldatetime for {input_prefix}'

    options_by_value = {}
    for radio in radios:
        radio_input = radio.select_one('input[type="radio"]')
        assert radio_input is not None, f'Expected radio input inside .radio for {input_prefix}'
        value = radio_input.get('value')
        assert value, f'Expected non-empty value on radio input for {input_prefix}'
        options_by_value[value] = radio

    for required_option in ('absolute', 'relative', 'relative_minutes'):
        assert required_option in options_by_value, (
            f'Missing {required_option!r} radio option inside .reldatetime for {input_prefix}'
        )

    for value, radio in options_by_value.items():
        if value == 'unset':
            continue
        controls = radio.select('.reldatetime-controls')
        assert len(controls) == 1, (
            f'Expected .reldatetime-controls wrapper for {value!r} option in {input_prefix}'
        )
        if value == 'relative':
            assert controls[0].select('.reldatetime-inline-group'), (
                f'Expected .reldatetime-inline-group for {value!r} option in {input_prefix}'
            )
            assert controls[0].select('.reldatetime-text'), (
                f'Expected .reldatetime-text for {value!r} option in {input_prefix}'
            )
        elif value == 'relative_minutes':
            assert controls[0].select('.reldatetime-text'), (
                f'Expected .reldatetime-text for {value!r} option in {input_prefix}'
            )
            assert not controls[0].select('.reldatetime-inline-group'), (
                f'Did not expect .reldatetime-inline-group for {value!r} option in {input_prefix}'
            )
        elif value == 'absolute':
            assert not controls[0].select('.reldatetime-inline-group'), (
                f'Did not expect .reldatetime-inline-group for {value!r} option in {input_prefix}'
            )


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver', COMPRESS_ENABLED=False, COMPRESS_OFFLINE=False)
def test_cancel_settings_tabs_and_dom_structure(organizer_client, organizer, event):
    url = reverse(
        'control:event.settings.cancel',
        kwargs={'organizer': organizer.slug, 'event': event.slug},
    )
    response = organizer_client.get(url)
    assert response.status_code == 200
    doc = BeautifulSoup(response.content.decode(), 'html.parser')

    # Static assets from both PR and upstream/dev must be present
    head_html = str(doc.select_one('head'))
    assert 'pretixcontrol/css/cancel-settings.css' in head_html
    assert 'pretixcontrol/css/settings-mobile.css' in head_html
    assert 'pretixcontrol/js/refund-settings.js' in head_html
    assert finders.find('pretixcontrol/js/ui/tabs.js') is not None
    script_srcs = [script.get('src', '') for script in doc.select('script[src]')]
    assert any(src.endswith('/pretixcontrol/js/ui/tabs.js') for src in script_srcs), (
        f'Expected script src ending with /pretixcontrol/js/ui/tabs.js, got {script_srcs}'
    )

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
    _assert_reldatetime_widget_dom(unpaid_tab, 'cancel_allow_user_until')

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
    _assert_reldatetime_widget_dom(paid_tab, 'cancel_allow_user_paid_until')

    # Tab 3: Order changes
    changes_tab = fieldsets[2]
    assert changes_tab.select_one('[name="change_allow_user_price"]') is not None
    assert changes_tab.select_one('[name^="change_allow_user_until"]') is not None
    _assert_reldatetime_widget_dom(changes_tab, 'change_allow_user_until')

    # Save section inside .cancel-settings-form
    submit_group = form.select_one('.form-group.submit-group')
    assert submit_group is not None
    assert submit_group.select_one('button.btn-save[type="submit"]') is not None


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_event_general_settings_order_modification_reldatetime(organizer_client, organizer, event):
    url = reverse(
        'control:event.settings',
        kwargs={'organizer': organizer.slug, 'event': event.slug},
    )
    response = organizer_client.get(url)
    assert response.status_code == 200
    doc = BeautifulSoup(response.content.decode(), 'html.parser')

    _assert_reldatetime_widget_dom(doc, 'settings-last_order_modification_date')


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_subevent_bulk_add_timeline_reldatetime(organizer_client, organizer, event):
    with scopes_disabled():
        event.has_subevents = True
        event.save(update_fields=['has_subevents'])

    url = reverse(
        'control:event.subevents.bulk',
        kwargs={'organizer': organizer.slug, 'event': event.slug},
    )
    response = organizer_client.get(url)
    assert response.status_code == 200
    doc = BeautifulSoup(response.content.decode(), 'html.parser')

    for field_name in ('rel_presale_start', 'rel_presale_end'):
        _assert_reldatetime_widget_dom(doc, field_name)
