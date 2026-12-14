import html
import io
import json
import re
from unittest.mock import patch

import pytest
from bs4 import BeautifulSoup
from django.core.exceptions import PermissionDenied, SuspiciousOperation
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db.utils import OperationalError
from django.http import Http404
from django.template.loader import render_to_string
from django.test import RequestFactory, override_settings
from django.urls import reverse
from django.utils import translation
from django.views import defaults as django_error_views
from django_scopes import scope
from hierarkey.proxy import HierarkeyProxy
from i18nfield.strings import LazyI18nString
from PIL import Image

from eventyay.base.models import Team
from eventyay.base.models.auth import StaffSession
from eventyay.base.settings import GlobalSettingsObject
from eventyay.base.views import errors as base_error_views
from eventyay.common.branding import (
    DEFAULT_PLATFORM_NAME,
    get_default_platform_icon_url,
    get_platform_branding,
    get_platform_icon_url,
    get_platform_name,
    resolve_platform_name_from_translations,
)
from eventyay.control.forms.global_settings import GlobalSettingsForm
from eventyay.multidomain.views import VideoSPAView


def make_image_bytes(image_format: str = 'PNG', size: tuple[int, int] = (80, 40)) -> bytes:
    buf = io.BytesIO()
    image = Image.new('RGBA', size, (33, 133, 208, 255))
    image.save(buf, format=image_format)
    return buf.getvalue()


def start_staff_session(client, staff_user):
    client.force_login(staff_user)
    session = client.session
    if not session.session_key:
        session.save()
    return StaffSession.objects.create(
        user=staff_user,
        session_key=session.session_key,
        comment='',
    )


def base_global_settings_post_data(**overrides) -> dict[str, str]:
    data = {
        'region': 'DE',
        'mail_from': 'admin@example.com',
        'email_vendor': 'smtp',
        'smtp_host': 'smtp.example.com',
        'smtp_port': '587',
        'anti_abuse_provider': 'disabled',
    }
    data.update(overrides)
    return data


def clear_platform_branding_settings():
    gs = GlobalSettingsObject()
    existing = gs.settings.get('platform_icon', as_type=str, default='') or ''
    if existing.startswith('file://'):
        path = existing[7:]
        if path and default_storage.exists(path):
            default_storage.delete(path)
    gs.settings.delete('platform_name')
    gs.settings.delete('platform_icon')


@pytest.fixture(autouse=True)
def reset_branding(db):
    clear_platform_branding_settings()
    yield
    clear_platform_branding_settings()


@pytest.mark.django_db
def test_defaults_and_existing_instance_name_preserved():
    with override_settings(INSTANCE_NAME='eventyay', LANGUAGE_CODE='en'):
        branding = get_platform_branding(lang='en')
        assert branding['name'] == DEFAULT_PLATFORM_NAME
        assert branding['icon_url'] == get_default_platform_icon_url()
        assert branding['has_custom_icon'] is False

    with override_settings(INSTANCE_NAME='Eventyay Dev', LANGUAGE_CODE='en'):
        assert get_platform_name(lang='en') == 'Eventyay Dev'
        assert get_platform_name(lang='de') == 'Eventyay Dev'

        gs = GlobalSettingsObject()
        gs.settings.set('platform_name', LazyI18nString({'en': 'Community Summit'}))
        assert get_platform_name(lang='en') == 'Community Summit'
        assert get_platform_name(lang='fr') == 'Community Summit'


def test_localized_name_resolution_and_fallbacks():
    translations = {
        'en': 'Open Events',
        'de': 'Offene Events',
        'ar': 'منصة الفعاليات',
        'zh-hans': '开源活动平台',
        'ja-jp': 'イベントプラットフォーム',
    }
    assert resolve_platform_name_from_translations(translations, lang='ar', default_lang='en') == 'منصة الفعاليات'
    assert resolve_platform_name_from_translations(translations, lang='zh_Hans', default_lang='en') == '开源活动平台'
    assert (
        resolve_platform_name_from_translations(translations, lang='ja', default_lang='en')
        == 'イベントプラットフォーム'
    )
    assert resolve_platform_name_from_translations(translations, lang='de-AT', default_lang='en') == 'Offene Events'
    assert resolve_platform_name_from_translations(translations, lang='es', default_lang='de') == 'Offene Events'
    assert (
        resolve_platform_name_from_translations({'fr': 'Sommet'}, lang='es', default_lang='de', fallback='Eventyay Dev')
        == 'Eventyay Dev'
    )


@pytest.mark.django_db
def test_platform_info_tab_order_redirect_and_localized_save(client, staff_user):
    start_staff_session(client, staff_user)
    settings_url = reverse('eventyay_admin:admin.global.settings')

    response = client.get(settings_url)
    assert response.status_code == 200
    html = response.content.decode('utf-8')
    assert 'id="tab-platform-info"' in html
    assert 'id="tab-meta-data"' in html
    assert html.index('id="tab-platform-info"') < html.index('id="tab-meta-data"')

    redirect_resp = client.get(f'{settings_url}?tab=platform-info')
    assert redirect_resp.status_code == 302
    assert redirect_resp['Location'] == f'{settings_url}#tab-platform-info'

    post_data = base_global_settings_post_data(
        platform_name_0='Open Tech Hub',
    )
    form = GlobalSettingsForm()
    locales = list(form.fields['platform_name'].widget.enabled_locales)
    post_data[f'platform_name_{locales.index("en")}'] = 'Open Tech Hub'
    post_data[f'platform_name_{locales.index("ar")}'] = 'مركز التقنية المفتوحة'
    post_data[f'platform_name_{locales.index("zh-hans")}'] = '开源技术中心'
    post_data[f'platform_name_{locales.index("ja-jp")}'] = 'オープンテックハブ'

    save_resp = client.post(settings_url, post_data)
    assert save_resp.status_code == 302

    assert get_platform_name(lang='en') == 'Open Tech Hub'
    assert get_platform_name(lang='ar') == 'مركز التقنية المفتوحة'
    assert get_platform_name(lang='zh-hans') == '开源技术中心'
    assert get_platform_name(lang='ja') == 'オープンテックハブ'
    assert get_platform_name(lang='fr') == 'Open Tech Hub'


@pytest.mark.django_db
@pytest.mark.parametrize(
    ('filename', 'payload', 'content_type'),
    [
        ('icon.png', make_image_bytes('PNG', (120, 40)), 'image/png'),
        ('icon.webp', make_image_bytes('WEBP', (96, 48)), 'image/webp'),
        (
            'icon.svg',
            (
                b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 32">'
                b'<rect width="64" height="32" fill="#2185d0"/></svg>'
            ),
            'image/svg+xml',
        ),
    ],
)
def test_platform_icon_valid_upload_and_reset(filename, payload, content_type):
    uploaded = SimpleUploadedFile(filename, payload, content_type=content_type)
    form = GlobalSettingsForm(data=base_global_settings_post_data(), files={'platform_icon': uploaded})
    assert form.is_valid(), form.errors
    form.save()

    gs = GlobalSettingsObject()
    stored = gs.settings.get('platform_icon', as_type=str)
    assert stored and stored.startswith('file://')
    stored_path = stored[7:]
    assert default_storage.exists(stored_path)
    assert get_platform_icon_url(gs=gs) == default_storage.url(stored_path)

    # Reset back to default icon via clear checkbox
    reset_form = GlobalSettingsForm(data=base_global_settings_post_data(**{'platform_icon-clear': 'on'}))
    assert reset_form.is_valid(), reset_form.errors
    reset_form.save()

    assert not default_storage.exists(stored_path)
    assert get_platform_icon_url() == get_default_platform_icon_url()


@pytest.mark.django_db
@pytest.mark.parametrize(
    ('filename', 'payload', 'content_type'),
    [
        (
            'xss.svg',
            b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>',
            'image/svg+xml',
        ),
        (
            'event.svg',
            b'<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)"><rect width="10" height="10"/></svg>',
            'image/svg+xml',
        ),
        (
            'foreign.svg',
            b'<svg xmlns="http://www.w3.org/2000/svg"><foreignObject><div>x</div></foreignObject></svg>',
            'image/svg+xml',
        ),
        (
            'style.svg',
            b'<svg xmlns="http://www.w3.org/2000/svg"><style>@import url("https://evil.example/a.css");</style></svg>',
            'image/svg+xml',
        ),
        (
            'ext.svg',
            b'<svg xmlns="http://www.w3.org/2000/svg"><image href="https://evil.example/track.png"/></svg>',
            'image/svg+xml',
        ),
        (
            'dtd.svg',
            b'<!DOCTYPE svg [<!ENTITY x "hello">]><svg xmlns="http://www.w3.org/2000/svg"><text>&x;</text></svg>',
            'image/svg+xml',
        ),
        (
            'entity.svg',
            b'<!ENTITY x "hello"><svg xmlns="http://www.w3.org/2000/svg"/>',
            'image/svg+xml',
        ),
        ('fake.png', b'not a real png image', 'image/png'),
        ('bad.html', b'<html><body>nope</body></html>', 'text/html'),
    ],
)
def test_platform_icon_rejects_invalid_or_malicious_files(filename, payload, content_type):
    uploaded = SimpleUploadedFile(filename, payload, content_type=content_type)
    form = GlobalSettingsForm(data=base_global_settings_post_data(), files={'platform_icon': uploaded})
    assert not form.is_valid()
    assert 'platform_icon' in form.errors


@pytest.mark.django_db
def test_platform_icon_storage_error_preserves_existing_icon_and_reports_error(client, staff_user):
    start_staff_session(client, staff_user)
    initial_upload = SimpleUploadedFile('initial.png', make_image_bytes('PNG'), content_type='image/png')
    init_form = GlobalSettingsForm(data=base_global_settings_post_data(), files={'platform_icon': initial_upload})
    assert init_form.is_valid(), init_form.errors
    init_form.save()

    gs = GlobalSettingsObject()
    original_value = gs.settings.get('platform_icon', as_type=str)
    original_path = original_value[7:]

    replacement = SimpleUploadedFile('replacement.png', make_image_bytes('PNG'), content_type='image/png')
    with (
        patch('django.core.files.storage.default_storage.save', side_effect=OSError('Disk full')),
        patch('django.core.files.storage.default_storage.delete') as mock_delete,
    ):
        resp = client.post(
            reverse('eventyay_admin:admin.global.settings'),
            {**base_global_settings_post_data(), 'platform_icon': replacement},
            follow=True,
        )
        mock_delete.assert_not_called()

    assert resp.status_code == 200
    assert default_storage.exists(original_path)
    assert gs.settings.get('platform_icon', as_type=str) == original_value
    assert 'Could not save the uploaded image' in resp.content.decode('utf-8')


@pytest.mark.django_db
def test_platform_icon_failed_persistence_retains_old_file_and_cleans_up_new_upload():
    initial_upload = SimpleUploadedFile('initial.png', make_image_bytes('PNG'), content_type='image/png')
    init_form = GlobalSettingsForm(data=base_global_settings_post_data(), files={'platform_icon': initial_upload})
    assert init_form.is_valid(), init_form.errors
    init_form.save()

    gs = GlobalSettingsObject()
    original_value = gs.settings.get('platform_icon', as_type=str)
    original_path = original_value[7:]

    # Failure AFTER platform_icon is written must roll back atomically and clean up the new upload
    replacement = SimpleUploadedFile('replacement.png', make_image_bytes('PNG'), content_type='image/png')
    form = GlobalSettingsForm(
        data=base_global_settings_post_data(mail_from='updated@example.com', smtp_host='smtp2.example.com'),
        files={'platform_icon': replacement},
    )
    assert form.is_valid(), form.errors

    original_set = HierarkeyProxy.set
    icon_written = False

    def fail_after_platform_icon(proxy, key, value):
        nonlocal icon_written
        if icon_written:
            raise RuntimeError('Later setting write failed')
        result = original_set(proxy, key, value)
        if key == 'platform_icon':
            icon_written = True
        return result

    with (
        patch.object(HierarkeyProxy, 'set', autospec=True, side_effect=fail_after_platform_icon),
        pytest.raises(RuntimeError, match='Later setting write failed'),
    ):
        form.save()

    assert icon_written is True
    assert GlobalSettingsObject().settings.get('platform_icon', as_type=str) == original_value
    assert default_storage.exists(original_path)
    new_stored = form.cleaned_data['platform_icon'][7:]
    assert new_stored != original_path
    assert not default_storage.exists(new_stored)

    # Failure during reset must also roll back and retain the existing icon file
    reset_form = GlobalSettingsForm(
        data=base_global_settings_post_data(**{'platform_icon-clear': 'on', 'region': 'US'})
    )
    assert reset_form.is_valid(), reset_form.errors
    with (
        patch.object(HierarkeyProxy, 'set', autospec=True, side_effect=RuntimeError('Reset write failed')),
        pytest.raises(RuntimeError, match='Reset write failed'),
    ):
        reset_form.save()

    assert GlobalSettingsObject().settings.get('platform_icon', as_type=str) == original_value
    assert default_storage.exists(original_path)


@pytest.mark.django_db
def test_concurrent_locale_edits_merge_without_overwriting(client, staff_user):
    start_staff_session(client, staff_user)
    gs = GlobalSettingsObject()
    gs.settings.set('platform_name', LazyI18nString({'en': 'Initial Name'}))
    settings_url = reverse('eventyay_admin:admin.global.settings')

    def get_baseline() -> str:
        resp = client.get(settings_url)
        assert resp.status_code == 200
        soup = BeautifulSoup(resp.content, 'html.parser')
        baseline_input = soup.select_one('input[name="platform_name_baseline"]')
        assert baseline_input is not None
        return baseline_input['value']

    # Admin A and Admin B both load the settings page before either saves
    baseline_a = get_baseline()
    baseline_b = get_baseline()

    locales = list(GlobalSettingsForm().fields['platform_name'].widget.enabled_locales)
    en_key = f'platform_name_{locales.index("en")}'
    de_key = f'platform_name_{locales.index("de")}'
    fr_key = f'platform_name_{locales.index("fr")}'

    # Admin A saves German first
    resp_a = client.post(
        settings_url,
        base_global_settings_post_data(
            platform_name_baseline=baseline_a,
            **{en_key: 'Initial Name', de_key: 'Deutscher Name'},
        ),
    )
    assert resp_a.status_code == 302
    assert get_platform_name(lang='de') == 'Deutscher Name'

    # Admin B submits French after A saved, leaving German blank from B's earlier GET
    resp_b = client.post(
        settings_url,
        base_global_settings_post_data(
            platform_name_baseline=baseline_b,
            **{en_key: 'Initial Name', de_key: '', fr_key: 'Nom Francais'},
        ),
    )
    assert resp_b.status_code == 302

    assert get_platform_name(lang='en') == 'Initial Name'
    assert get_platform_name(lang='de') == 'Deutscher Name'
    assert get_platform_name(lang='fr') == 'Nom Francais'

    # Explicitly clearing a locale that was present in the page baseline still deletes it
    baseline_c = get_baseline()
    resp_c = client.post(
        settings_url,
        base_global_settings_post_data(
            platform_name_baseline=baseline_c,
            **{en_key: 'Initial Name', de_key: '', fr_key: 'Nom Francais'},
        ),
    )
    assert resp_c.status_code == 302
    assert get_platform_name(lang='de') == 'Initial Name'
    assert get_platform_name(lang='fr') == 'Nom Francais'


@pytest.mark.django_db
def test_jinja_account_template_escapes_configured_platform_name():
    gs = GlobalSettingsObject()
    gs.settings.set('platform_name', LazyI18nString({'en': '<script>alert(1)</script>'}))
    rendered = render_to_string('account/base.jinja')
    assert '<script>alert(1)</script>' not in rendered
    assert '&lt;script&gt;alert(1)&lt;/script&gt;' in rendered


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_platform_branding_consistent_across_components_and_languages(client, staff_user, organizer, event, tmp_path):
    start_staff_session(client, staff_user)
    with scope(organizer=organizer):
        team = Team.objects.create(
            organizer=organizer,
            name='Branding Staff Team',
            all_events=True,
            can_change_event_settings=True,
            can_change_submissions=True,
            can_view_orders=True,
            can_change_orders=True,
        )
        team.members.add(staff_user)

    icon_upload = SimpleUploadedFile('brand.png', make_image_bytes('PNG', (100, 40)), content_type='image/png')
    form = GlobalSettingsForm(data=base_global_settings_post_data(), files={'platform_icon': icon_upload})
    assert form.is_valid(), form.errors
    form.save()

    gs = GlobalSettingsObject()
    gs.settings.set(
        'platform_name',
        LazyI18nString({'en': 'FOSS Events', 'ar': 'فعاليات مفتوحة'}),
    )
    expected_icon_url = get_platform_icon_url(gs=gs)

    urls = [
        reverse('presale:index'),
        reverse('eventyay_common:dashboard'),
        reverse('eventyay_common:event.index', kwargs={'organizer': organizer.slug, 'event': event.slug}),
        reverse('control:event.index', kwargs={'organizer': organizer.slug, 'event': event.slug}),
        reverse('orga:event.dashboard', kwargs={'organizer': organizer.slug, 'event': event.slug}),
        reverse('eventyay_admin:admin.global.settings'),
    ]

    for url in urls:
        resp = client.get(url)
        assert resp.status_code == 200, url
        soup = BeautifulSoup(resp.content, 'html.parser')
        brand = soup.select_one('nav.navbar .navbar-brand')
        assert brand is not None, f'Missing navbar-brand on {url}'
        assert 'FOSS Events' in brand.get_text(), f'Missing platform name on {url}'
        icon_img = brand.select_one('img')
        assert icon_img is not None and icon_img.get('src') == expected_icon_url, f'Wrong icon on {url}'

    # Verify Allauth Jinja2 base template renders configured platform name and icon
    jinja_soup = BeautifulSoup(render_to_string('account/base.jinja'), 'html.parser')
    jinja_brand = jinja_soup.select_one('nav.navbar .navbar-brand')
    assert jinja_brand is not None
    assert 'FOSS Events' in jinja_brand.get_text()
    assert jinja_brand.select_one('img').get('src') == expected_icon_url

    # Switch UI language to Arabic (RTL) and verify immediate localized rendering
    staff_user.locale = 'ar'
    staff_user.save(update_fields=['locale'])
    client.cookies['eventyay_language'] = 'ar'
    with translation.override('ar'):
        ar_resp = client.get(reverse('eventyay_common:dashboard'))
        assert ar_resp.status_code == 200
        ar_soup = BeautifulSoup(ar_resp.content, 'html.parser')
        ar_brand = ar_soup.select_one('nav.navbar .navbar-brand')
        assert ar_brand is not None
        assert 'فعاليات مفتوحة' in ar_brand.get_text()
        assert ar_soup.html.get('dir') == 'rtl'

        ar_jinja = BeautifulSoup(render_to_string('account/base.jinja'), 'html.parser')
        assert 'فعاليات مفتوحة' in ar_jinja.select_one('nav.navbar .navbar-brand').get_text()

        # Verify Video SPA injects localized branding payload and replaces <title> on built HTML
        (tmp_path / 'index.html').write_text(
            '<!doctype html><html><head><title>eventyay</title>'
            '<script type="module" src="/main.js"></script></head><body></body></html>',
            encoding='utf-8',
        )
        factory = RequestFactory()
        video_req = factory.get(f'/video/event/{organizer.slug}/{event.slug}/')
        video_req.user = staff_user
        video_req.session = client.session
        video_req.ui_language = 'ar'
        with (
            scope(event=event),
            override_settings(VITE_DEV_MODE=False),
            patch('eventyay.multidomain.views.VIDEO_DIST_DIR', tmp_path),
        ):
            video_resp = VideoSPAView.as_view(is_organizer=True)(
                video_req, organizer=organizer.slug, event=event.slug
            )
        assert video_resp.status_code == 200
        video_html = video_resp.content.decode('utf-8')
        assert f'<title>{html.escape(f"{event.name} :: فعاليات مفتوحة")}</title>' in video_html
        match = re.search(r'window\.eventyay=(\{.*?\})</script>', video_html)
        assert match is not None
        injected = json.loads(match.group(1))
        assert injected['platformBranding']['name'] == 'فعاليات مفتوحة'
        assert injected['platformBranding']['iconUrl'] == expected_icon_url
        assert injected['platformBranding']['translations']['en'] == 'FOSS Events'
        assert injected['platformBranding']['translations']['ar'] == 'فعاليات مفتوحة'

        # Verify Video SPA title escaping and callable re.sub replacement with HTML chars and backslashes
        gs.settings.set('platform_name', LazyI18nString({'ar': r'A & B <Hub> \1'}))
        with (
            scope(event=event),
            override_settings(VITE_DEV_MODE=False),
            patch('eventyay.multidomain.views.VIDEO_DIST_DIR', tmp_path),
        ):
            escaped_video_resp = VideoSPAView.as_view(is_organizer=True)(
                video_req, organizer=organizer.slug, event=event.slug
            )
        assert escaped_video_resp.status_code == 200
        expected_escaped_title = html.escape(f'{event.name} :: A & B <Hub> \\1')
        assert f'<title>{expected_escaped_title}</title>' in escaped_video_resp.content.decode('utf-8')
        gs.settings.set('platform_name', LazyI18nString({'en': 'FOSS Events', 'ar': 'فعاليات مفتوحة'}))

        # Verify auth page uses configured custom platform icon rather than hardcoded eventyay-logo.svg
        anon_client = client.__class__()
        auth_resp = anon_client.get(reverse('auth.login'))
        assert auth_resp.status_code == 200
        auth_html = auth_resp.content.decode('utf-8')
        assert expected_icon_url in auth_html
        assert 'eventyay-logo.svg' not in auth_html


@pytest.mark.django_db
def test_error_pages_use_configured_branding_and_fallback_safely():
    icon_upload = SimpleUploadedFile('brand.png', make_image_bytes('PNG', (100, 40)), content_type='image/png')
    form = GlobalSettingsForm(data=base_global_settings_post_data(), files={'platform_icon': icon_upload})
    assert form.is_valid(), form.errors
    form.save()

    gs = GlobalSettingsObject()
    gs.settings.set('platform_name', LazyI18nString({'en': 'FOSS Events', 'ar': 'فعاليات مفتوحة'}))
    expected_icon_url = get_platform_icon_url(gs=gs)

    factory = RequestFactory()
    req = factory.get('/missing-page/')
    req.ui_language = 'ar'

    error_responses = [
        (400, django_error_views.bad_request(req, SuspiciousOperation('bad'))),
        (403, django_error_views.permission_denied(req, PermissionDenied('denied'))),
        (404, base_error_views.page_not_found(req, Http404('not found'))),
        (500, base_error_views.server_error(req)),
        (403, base_error_views.csrf_failure(req, reason='csrf')),
    ]
    for expected_status, resp in error_responses:
        assert resp.status_code == expected_status
        html = resp.content.decode('utf-8')
        assert 'فعاليات مفتوحة' in html
        assert expected_icon_url in html
        assert 'eventyay-logo.svg' not in html

    # Verify 500 error view still renders cleanly if DB/cache fails
    with patch('eventyay.common.branding.get_platform_branding', side_effect=OperationalError('DB down')):
        fallback_resp = base_error_views.server_error(req)
    assert fallback_resp.status_code == 500
    assert get_default_platform_icon_url() in fallback_resp.content.decode('utf-8')

    # Verify fallback error_brand fragment switches between configured branding and default logo
    branded_fragment = render_to_string(
        'error_brand.html',
        {
            'platform_name': 'فعاليات مفتوحة',
            'platform_icon_url': expected_icon_url,
            'platform_branding': get_platform_branding(lang='ar', gs=gs),
        },
    )
    assert 'فعاليات مفتوحة' in branded_fragment
    assert expected_icon_url in branded_fragment
    assert 'eventyay-logo.svg' not in branded_fragment
    assert 'eventyay-logo.svg' in render_to_string('error_brand.html', {})
