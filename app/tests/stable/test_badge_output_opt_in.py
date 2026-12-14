from datetime import timedelta
from decimal import Decimal
from io import BytesIO

import pytest
from django.utils.timezone import now
from django_scopes import scope
from i18nfield.strings import LazyI18nString
from pypdf import PdfReader
from rest_framework.test import APIClient

from eventyay.base.models import (
    Device,
    Event,
    Order,
    OrderPayment,
    OrderPosition,
    Product,
    Quota,
)
from eventyay.base.models.devices import generate_api_token
from eventyay.base.pdf import Renderer
from eventyay.base.services.export import ExportError
from eventyay.base.services.tickets import get_tickets_for_order
from eventyay.base.signals import register_ticket_outputs
from eventyay.plugins.badges.exporters import OPTIONS, render_badges, render_pdf
from eventyay.plugins.badges.models import BadgeProduct
from eventyay.plugins.badges.providers import BadgeOutputProvider


@pytest.fixture
def badge_event(db, organizer, settings):
    settings.SITE_URL = 'https://testserver'
    settings.SITE_NETLOC = 'testserver'
    with scope(organizer=organizer):
        event = Event.objects.create(
            organizer=organizer,
            name='Badge Opt-In Event',
            slug='badge-opt-in',
            date_from=now() + timedelta(days=30),
            date_to=now() + timedelta(days=31),
            currency='USD',
            locale='en',
            plugins='eventyay.plugins.badges',
            live=True,
            tickets_published=True,
            private_testmode=False,
        )
        event.settings.ticket_download = True
        event.settings.ticketoutput_pdf__enabled = True
        event.settings.mail_attach_tickets = True
        event.settings.attendee_names_asked = True
        event.settings.require_registered_account_for_tickets = False

        default_layout = event.badge_layouts.create(name='Default Badge', default=True)
        vip_layout = event.badge_layouts.create(name='VIP Badge', default=False)

        quota = Quota.objects.create(event=event, name='All', size=100)
        general_product = Product.objects.create(
            event=event,
            name='General Ticket',
            default_price=Decimal('20.00'),
            admission=True,
        )
        vip_product = Product.objects.create(
            event=event,
            name='VIP Ticket',
            default_price=Decimal('50.00'),
            admission=True,
        )
        BadgeProduct.objects.create(product=vip_product, layout=vip_layout)

        badge_only_product = Product.objects.create(
            event=event,
            name='Badge Only Pass',
            default_price=Decimal('0.00'),
            admission=True,
            generate_tickets=False,
        )
        no_badge_product = Product.objects.create(
            event=event,
            name='No Badge Pass',
            default_price=Decimal('10.00'),
            admission=True,
        )
        BadgeProduct.objects.create(product=no_badge_product, layout=None)

        for product in (general_product, vip_product, badge_only_product, no_badge_product):
            quota.products.add(product)

        yield {
            'organizer': organizer,
            'event': event,
            'default_layout': default_layout,
            'vip_layout': vip_layout,
            'general_product': general_product,
            'vip_product': vip_product,
            'badge_only_product': badge_only_product,
            'no_badge_product': no_badge_product,
        }


def create_order(event, positions_spec, *, status=Order.STATUS_PAID, total=None):
    with scope(organizer=event.organizer):
        if total is None:
            total = sum(price for _product, price, _name in positions_spec)
        order = Order.objects.create(
            event=event,
            email='buyer@example.com',
            status=status,
            datetime=now(),
            expires=now() + timedelta(days=7),
            total=total,
            locale='en',
        )
        positions = []
        for idx, (product, price, name) in enumerate(positions_spec, start=1):
            pos = OrderPosition.objects.create(
                order=order,
                product=product,
                price=price,
                positionid=idx,
                attendee_name_parts={'full_name': name, '_scheme': 'full'},
                attendee_email=f'attendee{idx}@example.com',
            )
            positions.append(pos)
        return order, positions


def create_checkin_device(organizer):
    with scope(organizer=organizer):
        return Device.objects.create(
            organizer=organizer,
            all_events=True,
            name='Check-In Desk',
            initialized=now(),
            api_token=generate_api_token(),
            security_profile='eventyay_checkin',
        )


def device_client(device):
    api_client = APIClient()
    api_client.credentials(HTTP_AUTHORIZATION='Device ' + device.api_token)
    return api_client


def presale_order_url(event, order, suffix=''):
    return f'/{event.organizer.slug}/{event.slug}/order/{order.code}/{order.secret}/{suffix}'


def presale_position_url(event, order, position, suffix=''):
    return (
        f'/{event.organizer.slug}/{event.slug}/ticket/'
        f'{order.code}/{position.positionid}/{position.web_secret}/{suffix}'
    )


def ticket_settings_url(event):
    return f'/control/event/{event.organizer.slug}/{event.slug}/settings/tickets'


@pytest.mark.django_db
def test_badge_output_disabled_by_default_and_requires_plugin(badge_event):
    event = badge_event['event']

    provider = BadgeOutputProvider(event)
    assert event.settings.get('ticketoutput_badge__enabled', as_type=bool) is False
    assert provider.is_enabled is False

    event.settings.ticketoutput_badge__enabled = True
    assert BadgeOutputProvider(event).is_enabled is True

    event.plugins = ''
    event.save(update_fields=['plugins'])
    assert BadgeOutputProvider(event).is_enabled is False


@pytest.mark.django_db
def test_ticket_settings_ui_toggles_badge_output_only_when_plugin_enabled(
    badge_event, organizer_client
):
    event = badge_event['event']
    url = ticket_settings_url(event)

    response = organizer_client.get(url)
    assert response.status_code == 200
    html = response.content.decode()
    assert 'ticketoutput_badge__enabled' in html
    assert 'check-in stations' in html

    response = organizer_client.post(
        url,
        {
            'ticket_download': 'on',
            'ticket_download_nonadm': 'on',
            'ticket_secret_generator': 'random',
            'ticketoutput_pdf__enabled': 'on',
            'ticketoutput_badge__enabled': 'on',
        },
        follow=True,
    )
    assert response.status_code == 200
    event.settings.flush()
    assert event.settings.get('ticketoutput_badge__enabled', as_type=bool) is True

    response = organizer_client.post(
        url,
        {
            'ticket_download': 'on',
            'ticket_download_nonadm': 'on',
            'ticket_secret_generator': 'random',
            'ticketoutput_pdf__enabled': 'on',
        },
        follow=True,
    )
    assert response.status_code == 200
    event.settings.flush()
    assert event.settings.get('ticketoutput_badge__enabled', as_type=bool) is False

    # Preview works when a default badge layout exists and degrades cleanly without one.
    preview_url = f'{url}/preview/badge'
    preview_resp = organizer_client.get(preview_url)
    assert preview_resp.status_code == 200
    assert preview_resp['Content-Type'] == 'application/pdf'
    assert b''.join(preview_resp.streaming_content).startswith(b'%PDF')

    event.badge_layouts.all().delete()
    no_layout_preview = organizer_client.get(preview_url)
    assert no_layout_preview.status_code == 302

    # When Badges plugin is disabled, Badge output setting is hidden.
    event.plugins = ''
    event.save(update_fields=['plugins'])
    disabled_resp = organizer_client.get(url)
    assert disabled_resp.status_code == 200
    assert 'ticketoutput_badge__enabled' not in disabled_resp.content.decode()


@pytest.mark.django_db
@pytest.mark.parametrize('is_free', [False, True])
def test_order_confirmation_and_resend_emails_respect_badge_setting(
    badge_event, mailoutbox, django_capture_on_commit_callbacks, is_free
):
    event = badge_event['event']
    product = badge_event['general_product']
    price = Decimal('0.00') if is_free else Decimal('20.00')

    # Disabled by default: confirmation, resent, and attendee-specific emails attach only PDF tickets.
    order, positions = create_order(
        event,
        [(product, price, 'Ada Lovelace')],
        status=Order.STATUS_PENDING,
        total=price,
    )
    with scope(organizer=event.organizer), django_capture_on_commit_callbacks(execute=True):
        payment = order.payments.create(
            provider='manual',
            amount=order.total,
            state=OrderPayment.PAYMENT_STATE_CREATED,
        )
        payment.confirm(send_mail=True)

    assert len(mailoutbox) == 1
    attachments = mailoutbox[0].attachments
    assert any(name.endswith('-pdf.pdf') for name, _content, _mime in attachments)
    assert not any('badge' in name for name, _content, _mime in attachments)

    mailoutbox.clear()
    with scope(organizer=event.organizer), django_capture_on_commit_callbacks(execute=True):
        positions[0].send_mail(
            subject='Your ticket',
            template=LazyI18nString('Here is your ticket'),
            context={},
            log_entry_type='eventyay.event.order.email.sent',
            attach_tickets=True,
        )
    assert len(mailoutbox) == 1
    assert any(name.endswith('-pdf.pdf') for name, _c, _m in mailoutbox[0].attachments)
    assert not any('badge' in name for name, _c, _m in mailoutbox[0].attachments)

    # Explicitly enabled: confirmation, resent, and attendee-specific emails attach both ticket and badge PDFs.
    mailoutbox.clear()
    event.settings.ticketoutput_badge__enabled = True

    with scope(organizer=event.organizer), django_capture_on_commit_callbacks(execute=True):
        order.send_mail(
            subject='Order confirmation',
            template=LazyI18nString('Resent confirmation'),
            context={},
            log_entry_type='eventyay.event.order.email.sent',
            attach_tickets=True,
        )
    assert len(mailoutbox) == 1
    resent_attachments = {name: content for name, content, _mime in mailoutbox[0].attachments}
    assert any(name.endswith('-pdf.pdf') for name in resent_attachments)
    badge_names = [name for name in resent_attachments if name.endswith('-badge.pdf')]
    assert len(badge_names) == 1
    assert resent_attachments[badge_names[0]].startswith(b'%PDF')

    mailoutbox.clear()
    with scope(organizer=event.organizer), django_capture_on_commit_callbacks(execute=True):
        positions[0].send_mail(
            subject='Attendee ticket',
            template=LazyI18nString('Attendee copy'),
            context={},
            log_entry_type='eventyay.event.order.email.sent',
            attach_tickets=True,
        )
    assert len(mailoutbox) == 1
    pos_attachments = {name: content for name, content, _mime in mailoutbox[0].attachments}
    assert any(name.endswith('-pdf.pdf') for name in pos_attachments)
    assert any(name.endswith('-badge.pdf') for name in pos_attachments)


@pytest.mark.django_db
def test_multi_ticket_multiple_layouts_and_no_badge_product_tickets(badge_event):
    event = badge_event['event']
    general = badge_event['general_product']
    vip = badge_event['vip_product']
    no_badge = badge_event['no_badge_product']

    order_multi, _ = create_order(
        event,
        [
            (general, Decimal('20.00'), 'General Guest'),
            (vip, Decimal('50.00'), 'VIP Guest'),
        ],
    )
    order_no_badge, _ = create_order(
        event,
        [(no_badge, Decimal('10.00'), 'No Badge Guest')],
    )

    with scope(organizer=event.organizer):
        # Disabled by default: neither order gets badge PDFs.
        assert [name for name, _ct in get_tickets_for_order(order_multi)] == [
            f'{event.slug.upper()}-{order_multi.code}-pdf.pdf'
        ]

        # Enabled: multi-ticket order with two different badge layouts generates a 2-page badge PDF.
        event.settings.ticketoutput_badge__enabled = True
        tickets_multi = dict(get_tickets_for_order(order_multi))
        badge_name = f'{event.slug.upper()}-{order_multi.code}-badge.pdf'
        assert f'{event.slug.upper()}-{order_multi.code}-pdf.pdf' in tickets_multi
        assert badge_name in tickets_multi
        badge_reader = PdfReader(BytesIO(tickets_multi[badge_name].file.read()))
        assert len(badge_reader.pages) == 2

        # Order whose only product explicitly opts out of badges (layout=None) skips badge generation cleanly.
        tickets_no_badge = [name for name, _ct in get_tickets_for_order(order_no_badge)]
        assert tickets_no_badge == [f'{event.slug.upper()}-{order_no_badge.code}-pdf.pdf']


@pytest.mark.django_db
def test_public_order_pages_and_direct_download_endpoints(badge_event, client):
    event = badge_event['event']
    order, positions = create_order(
        event,
        [(badge_event['general_product'], Decimal('20.00'), 'Public Attendee')],
    )
    pos = positions[0]

    order_url = presale_order_url(event, order)
    position_url = presale_position_url(event, order, pos)
    combined_badge_dl = presale_order_url(event, order, 'download/badge')
    single_badge_dl = presale_order_url(event, order, f'download/{pos.pk}/badge')
    position_badge_dl = presale_position_url(event, order, pos, f'download/{pos.pk}/badge')
    single_pdf_dl = presale_order_url(event, order, f'download/{pos.pk}/pdf')

    # Disabled by default: public order & position pages hide badge download, direct URLs reject badge download.
    assert 'Download Badge' not in client.get(order_url).content.decode()
    assert 'Download Badge' not in client.get(position_url).content.decode()

    for dl_url in (combined_badge_dl, single_badge_dl, position_badge_dl):
        resp_get = client.get(dl_url)
        assert not resp_get.get('Content-Type', '').startswith('application/pdf')
        resp_post = client.post(dl_url)
        assert not resp_post.get('Content-Type', '').startswith('application/pdf')

    # Regular PDF ticket download still works.
    pdf_resp = client.post(single_pdf_dl, follow=True)
    assert pdf_resp.status_code == 200
    assert pdf_resp['Content-Type'] == 'application/pdf'
    assert b''.join(pdf_resp.streaming_content).startswith(b'%PDF')

    # Explicitly enabled: public pages show Download Badge and direct URLs return badge PDF.
    event.settings.ticketoutput_badge__enabled = True
    assert 'Download Badge' in client.get(order_url).content.decode()
    assert 'Download Badge' in client.get(position_url).content.decode()

    for dl_url in (combined_badge_dl, single_badge_dl, position_badge_dl):
        resp_post = client.post(dl_url, follow=True)
        assert resp_post.status_code == 200
        assert resp_post['Content-Type'] == 'application/pdf'
        assert b''.join(resp_post.streaming_content).startswith(b'%PDF')


@pytest.mark.django_db
def test_organizer_and_checkin_badge_access_works_when_attendee_output_disabled(
    badge_event, organizer_client, client, allow_all_entitlements
):
    event = badge_event['event']
    order, positions = create_order(
        event,
        [
            (badge_event['general_product'], Decimal('20.00'), 'Regular Attendee'),
            (badge_event['badge_only_product'], Decimal('0.00'), 'Badge Only Attendee'),
        ],
    )
    regular_pos, badge_only_pos = positions

    # Attendee-facing badge output remains disabled.
    assert event.settings.get('ticketoutput_badge__enabled', as_type=bool) is False

    # 1. Organizer control interface retains Print/Download Badges regardless of attendee setting.
    control_order_resp = organizer_client.get(
        f'/control/event/{event.organizer.slug}/{event.slug}/orders/{order.code}/'
    )
    assert control_order_resp.status_code == 200
    control_html = control_order_resp.content.decode()
    assert 'Download Badges' in control_html
    assert 'Print Badges' in control_html
    assert 'Print Badge' in control_html

    # 2. Check-in device / organizer API exposes combined order and position badge downloads
    # (including position downloads for badge-only products) when attendee output is disabled.
    device = create_checkin_device(event.organizer)
    api_client = device_client(device)

    order_resp = api_client.get(
        f'/api/v1/organizers/{event.organizer.slug}/events/{event.slug}/orders/{order.code}/'
    )
    assert order_resp.status_code == 200
    assert any(d['output'] == 'badge' for d in order_resp.data['downloads'])

    no_badge_order, _ = create_order(
        event,
        [(badge_event['no_badge_product'], Decimal('10.00'), 'No Badge Order')],
        total=Decimal('10.00'),
    )
    no_badge_order_resp = api_client.get(
        f'/api/v1/organizers/{event.organizer.slug}/events/{event.slug}/orders/{no_badge_order.code}/'
    )
    assert no_badge_order_resp.status_code == 200
    assert not any(d['output'] == 'badge' for d in no_badge_order_resp.data['downloads'])

    for pos in (regular_pos, badge_only_pos):
        pos_resp = api_client.get(
            f'/api/v1/organizers/{event.organizer.slug}/events/{event.slug}/orderpositions/{pos.pk}/'
        )
        assert pos_resp.status_code == 200
        badge_entry = next(d for d in pos_resp.data['downloads'] if d['output'] == 'badge')
        assert badge_entry['layout'] == badge_event['default_layout'].pk

        dl_resp = api_client.get(
            f'/api/v1/organizers/{event.organizer.slug}/events/{event.slug}/orderpositions/{pos.pk}/download/badge/',
            HTTP_ACCEPT='application/pdf',
        )
        assert dl_resp.status_code == 200
        assert dl_resp['Content-Type'].startswith('application/pdf')
        assert dl_resp.content.startswith(b'%PDF')

    # 3. Unauthenticated/public API requests to badge download endpoints are rejected.
    unauth_client = APIClient()
    for api_path in (
        f'/api/v1/organizers/{event.organizer.slug}/events/{event.slug}/orderpositions/{regular_pos.pk}/download/badge/',
        f'/api/v1/organizers/{event.organizer.slug}/events/{event.slug}/orders/{order.code}/download/badge/',
    ):
        assert unauth_client.get(api_path).status_code in (401, 403)

    # 4. Badge-only product does not expose attendee-facing badge downloads even when opt-in is enabled.
    event.settings.ticketoutput_badge__enabled = True
    badge_only_order, _ = create_order(
        event,
        [(badge_event['badge_only_product'], Decimal('0.00'), 'Badge Only')],
        total=Decimal('0.00'),
    )
    with scope(organizer=event.organizer):
        assert get_tickets_for_order(badge_only_order) == []
    assert 'Download Badge' not in client.get(presale_order_url(event, badge_only_order)).content.decode()

    # 5. Direct badge rendering via exporter remains functional.
    with scope(organizer=event.organizer):
        rendered = render_pdf(event, [regular_pos, badge_only_pos], OPTIONS['one'])
        assert len(PdfReader(rendered).pages) == 2


@pytest.mark.django_db
def test_badge_layout_resolution_error_does_not_abort_other_tickets(badge_event, monkeypatch):
    event = badge_event['event']
    event.settings.ticketoutput_badge__enabled = True
    order, positions = create_order(
        event,
        [(badge_event['general_product'], Decimal('20.00'), 'Resilient Attendee')],
    )

    def _raise_error(self, *args, **kwargs):
        raise RuntimeError('Simulated layout resolution failure')

    monkeypatch.setattr(BadgeOutputProvider, 'is_available_for_order', _raise_error)
    monkeypatch.setattr(BadgeOutputProvider, 'is_available_for_position', _raise_error)

    with scope(organizer=event.organizer):
        combined_names = [name for name, _ct in get_tickets_for_order(order)]
        assert combined_names == [f'{event.slug.upper()}-{order.code}-pdf.pdf']

        pos_names = [name for name, _ct in get_tickets_for_order(order, base_position=positions[0])]
        assert pos_names == [f'{event.slug.upper()}-{order.code}-{positions[0].positionid}-pdf.pdf']


@pytest.mark.django_db
def test_mixed_order_hides_badge_button_for_non_badge_position(badge_event, client):
    event = badge_event['event']
    event.settings.ticketoutput_badge__enabled = True
    order, positions = create_order(
        event,
        [
            (badge_event['general_product'], Decimal('20.00'), 'Printable Guest'),
            (badge_event['no_badge_product'], Decimal('10.00'), 'No Badge Guest'),
        ],
    )
    printable_pos, no_badge_pos = positions

    html = client.get(presale_order_url(event, order)).content.decode()
    printable_dl = f'download/{printable_pos.pk}/badge'
    no_badge_dl = f'download/{no_badge_pos.pk}/badge'
    assert printable_dl in html
    assert no_badge_dl not in html
    assert f'download/{no_badge_pos.pk}/pdf' in html


@pytest.mark.django_db
def test_multiple_default_badge_layouts_do_not_break_public_order_page(badge_event, client):
    event = badge_event['event']
    event.settings.ticketoutput_badge__enabled = True
    event.badge_layouts.create(name='Duplicate Default', default=True)
    order, positions = create_order(
        event,
        [(badge_event['general_product'], Decimal('20.00'), 'Resilient Page Guest')],
    )

    with scope(organizer=event.organizer):
        provider = BadgeOutputProvider(event)
        assert provider.is_available_for_order(order) is False
        assert provider.is_available_for_position(positions[0]) is False

    resp = client.get(presale_order_url(event, order))
    assert resp.status_code == 200
    html = resp.content.decode()
    assert f'download/{positions[0].pk}/pdf' in html
    assert f'download/{positions[0].pk}/badge' not in html


@pytest.mark.django_db
def test_bulk_export_reports_ambiguous_default_without_breaking_assigned_layouts(badge_event):
    event = badge_event['event']
    event.badge_layouts.create(name='Duplicate Default', default=True)
    order, positions = create_order(
        event,
        [
            (badge_event['vip_product'], Decimal('50.00'), 'Assigned VIP'),
            (badge_event['general_product'], Decimal('20.00'), 'Default Dependent'),
        ],
    )
    vip_pos, general_pos = positions

    with scope(organizer=event.organizer):
        Renderer._register_fonts()
        pdf_writer, page_count = render_badges(event, [vip_pos], OPTIONS['one'])
        assert page_count == 1
        with pytest.raises(ExportError, match='Multiple default badge layouts'):
            render_badges(event, [vip_pos, general_pos], OPTIONS['one'])


@pytest.mark.django_db
def test_mixed_order_with_ambiguous_default_delivers_assigned_badge(badge_event):
    event = badge_event['event']
    event.settings.ticketoutput_badge__enabled = True
    event.badge_layouts.create(name='Duplicate Default', default=True)
    order, positions = create_order(
        event,
        [
            (badge_event['vip_product'], Decimal('50.00'), 'Assigned VIP Guest'),
            (badge_event['general_product'], Decimal('20.00'), 'Default Dependent Guest'),
        ],
    )

    with scope(organizer=event.organizer):
        provider = BadgeOutputProvider(event)
        assert provider.is_available_for_order(order) is True
        tickets = get_tickets_for_order(order)
        badge_files = [(name, content) for name, content in tickets if name.endswith('-badge.pdf')]
        assert len(badge_files) == 1
        with badge_files[0][1].file.open('rb') as badge_fh:
            assert len(PdfReader(badge_fh).pages) == 1

        # Also verify direct combined generation renders only the printable VIP badge (1 page)
        fname, ftype, raw_pdf = provider.generate_order(order)
        assert fname == f'badges_{order.code}.pdf'
        assert ftype == 'application/pdf'
        assert len(PdfReader(BytesIO(raw_pdf)).pages) == 1


@pytest.mark.django_db
def test_position_page_hides_badge_button_when_only_non_ticket_addon_has_badge(badge_event, client):
    event = badge_event['event']
    event.settings.ticketoutput_badge__enabled = True
    order, positions = create_order(
        event,
        [(badge_event['no_badge_product'], Decimal('10.00'), 'Main Without Badge')],
        total=Decimal('10.00'),
    )
    main_pos = positions[0]
    with scope(organizer=event.organizer):
        addon_pos = OrderPosition.objects.create(
            order=order,
            product=badge_event['badge_only_product'],
            addon_to=main_pos,
            price=Decimal('0.00'),
            positionid=2,
            attendee_name_parts={'full_name': 'Main Without Badge', '_scheme': 'full'},
            attendee_email='attendee1@example.com',
        )
        assert BadgeOutputProvider(event).is_available_for_position(addon_pos) is False

    html = client.get(presale_position_url(event, order, main_pos)).content.decode()
    assert f'download/{main_pos.pk}/pdf' in html
    assert 'Download Badge' not in html


@pytest.mark.django_db
def test_preview_allowed_requires_single_unambiguous_default_layout(badge_event, organizer_client):
    event = badge_event['event']
    with scope(organizer=event.organizer):
        assert BadgeOutputProvider(event).preview_allowed is True
        event.badge_layouts.create(name='Duplicate Default', default=True)
        assert BadgeOutputProvider(event).preview_allowed is False

    preview_url = f'/control/event/{event.organizer.slug}/{event.slug}/settings/tickets/preview/badge'
    resp = organizer_client.get(preview_url)
    assert resp.status_code == 302


@pytest.mark.django_db
def test_position_downloads_field_skips_badge_when_plugin_disabled(badge_event, monkeypatch):
    event = badge_event['event']
    event.settings.ticketoutput_badge__enabled = True
    order, positions = create_order(
        event,
        [(badge_event['general_product'], Decimal('20.00'), 'Plugin Toggle Attendee')],
    )
    event.plugins = 'eventyay.plugins.ticketoutputpdf'
    event.save(update_fields=['plugins'])

    device = create_checkin_device(event.organizer)
    api_client = device_client(device)

    orig_send = register_ticket_outputs.send
    monkeypatch.setattr(
        register_ticket_outputs,
        'send',
        lambda sender, **kwargs: [*orig_send(sender, **kwargs), (None, BadgeOutputProvider)],
    )
    pos_resp = api_client.get(
        f'/api/v1/organizers/{event.organizer.slug}/events/{event.slug}/orderpositions/{positions[0].pk}/'
    )
    assert pos_resp.status_code == 200
    assert not any(d['output'] == 'badge' for d in pos_resp.data['downloads'])
