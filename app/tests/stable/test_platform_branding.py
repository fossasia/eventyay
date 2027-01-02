import json
import re
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from django.conf import settings as django_settings
from django.contrib.auth.models import AnonymousUser
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import OperationalError, ProgrammingError
from django.template.loader import render_to_string
from django.test import Client, RequestFactory, override_settings
from django.urls import reverse
from django.utils import translation
from django_scopes import scope
from hierarkey.proxy import dirty_cache_keys
from i18nfield.strings import LazyI18nString
from jinja2 import FileSystemLoader
from PIL import Image

from eventyay.base.forms import SettingsForm
from eventyay.base.models import User
from eventyay.base.models.auth import StaffSession
from eventyay.base.settings import GlobalSettingsObject
from eventyay.common.branding import (
    DEFAULT_PLATFORM_ICON_STATIC,
    DEFAULT_PLATFORM_LOGO_STATIC,
    DEFAULT_PLATFORM_NAME,
    PLATFORM_ICON_SETTING,
    PLATFORM_NAME_SETTING,
    get_platform_branding,
    get_platform_branding_for_request,
    get_platform_icon_url,
    get_platform_name,
    validate_platform_icon,
)
from eventyay.control.forms.global_settings import GlobalSettingsForm
from eventyay.jinja import environment as jinja_environment
from eventyay.multidomain.views import VideoSPAView


@pytest.fixture(scope='module', autouse=True)
def isolate_branding_settings_cache():
    # Hierarkey clears dirty keys in on_commit callbacks. Test transactions roll
    # back instead, so isolate their queue and restore it after all rollbacks.
    token = dirty_cache_keys.set(set())
    try:
        yield
    finally:
        dirty_cache_keys.reset(token)
        # Some tests explicitly simulate another worker populating this cache.
        # Do not expose those rolled-back values to later test modules.
        cache.delete('hierarkey_global__global')


def make_raster_icon(fmt: str, filename: str, size=(64, 32)) -> SimpleUploadedFile:
    buf = BytesIO()
    img = Image.new('RGBA', size, (33, 133, 208, 255))
    img.save(buf, format=fmt)
    buf.seek(0)
    content_type = 'image/png' if fmt == 'PNG' else 'image/webp'
    return SimpleUploadedFile(filename, buf.read(), content_type=content_type)


def make_svg_icon(content: bytes, filename: str = 'brand.svg') -> SimpleUploadedFile:
    return SimpleUploadedFile(filename, content, content_type='image/svg+xml')


def create_admin_client() -> Client:
    admin = User.objects.create_user('branding-admin@example.com', 'testpass123', is_staff=True, is_superuser=True)
    client = Client()
    client.force_login(admin)
    session = client.session
    if not session.session_key:
        session.save()
    StaffSession.objects.create(user=admin, session_key=session.session_key, comment='')
    return client


@pytest.mark.django_db
def test_platform_info_tab_positioned_before_meta_data():
    form = GlobalSettingsForm()
    group_keys = [group[0] for group in form.field_groups]
    assert group_keys[0] == 'platform-info'
    assert group_keys[1] == 'meta-data'

    client = create_admin_client()
    response = client.get(reverse('eventyay_admin:admin.global.settings'))
    assert response.status_code == 200
    body = response.content.decode('utf-8')
    assert 'id="tab-platform-info"' in body
    assert body.index('id="tab-platform-info"') < body.index('id="tab-meta-data"')


@pytest.mark.django_db
def test_platform_name_localization_and_fallbacks():
    gs = GlobalSettingsObject().settings
    gs.delete(PLATFORM_NAME_SETTING)

    # Preserves configured INSTANCE_NAME for existing deployments.
    with override_settings(INSTANCE_NAME='Eventyay Custom Deployment'):
        assert get_platform_name(locale='en', global_settings=gs) == 'Eventyay Custom Deployment'

    # Falls back to 'eventyay' when INSTANCE_NAME is empty.
    with override_settings(INSTANCE_NAME=''):
        assert get_platform_name(locale='en', global_settings=gs) == DEFAULT_PLATFORM_NAME

    # Localized names including non-Latin & RTL scripts.
    localized = LazyI18nString({
        'en': 'OpenConf',
        'de': 'OffeneKonferenz',
        'ar': 'مؤتمر مفتوح',
        'ja': 'オープン会議',
    })
    gs.set(PLATFORM_NAME_SETTING, localized)

    with override_settings(LANGUAGE_CODE='en'):
        assert get_platform_name(locale='en', global_settings=gs) == 'OpenConf'
        assert get_platform_name(locale='de', global_settings=gs) == 'OffeneKonferenz'
        assert get_platform_name(locale='ar', global_settings=gs) == 'مؤتمر مفتوح'
        assert get_platform_name(locale='ja', global_settings=gs) == 'オープン会議'
        # Missing locale falls back to default platform language (en).
        assert get_platform_name(locale='fr', global_settings=gs) == 'OpenConf'

    # Active Django translation language is used automatically when locale is omitted.
    with translation.override('ar'):
        assert get_platform_name(global_settings=gs) == 'مؤتمر مفتوح'

    # Non-English-only configuration still resolves instead of dropping to default.
    gs.set(PLATFORM_NAME_SETTING, LazyI18nString({'ja': '日本語プラットフォーム'}))
    with override_settings(LANGUAGE_CODE='en'):
        assert get_platform_name(locale='fr', global_settings=gs) == '日本語プラットフォーム'


@pytest.mark.django_db
def test_platform_icon_validation_accepts_png_webp_and_safe_svg():
    validate_platform_icon(make_raster_icon('PNG', 'logo.png'))
    validate_platform_icon(make_raster_icon('WEBP', 'logo.webp'))
    safe_svg = (
        b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">'
        b'<defs><linearGradient id="g"><stop offset="0%" stop-color="#fff"/></linearGradient></defs>'
        b'<circle cx="16" cy="16" r="14" fill="url(#g)"/></svg>'
    )
    validate_platform_icon(make_svg_icon(safe_svg))
    validate_platform_icon(make_svg_icon(b'\xef\xbb\xbf<?xml version="1.0" encoding="UTF-8"?>' + safe_svg))


@pytest.mark.django_db
@pytest.mark.parametrize(
    'filename,payload',
    [
        ('evil.svg', b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'),
        ('onload.svg', b'<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)"></svg>'),
        ('js-href.svg', b'<svg xmlns="http://www.w3.org/2000/svg"><a href="javascript:alert(1)"></a></svg>'),
        ('ctrl-js-href.svg', b'<svg xmlns="http://www.w3.org/2000/svg"><a href="java&#10;script:alert(1)"></a></svg>'),
        ('ftp-href.svg', b'<svg xmlns="http://www.w3.org/2000/svg"><a href="ftp://example.invalid/x"></a></svg>'),
        ('file-href.svg', b'<svg xmlns="http://www.w3.org/2000/svg"><a href="file:///etc/passwd"></a></svg>'),
        ('style-import.svg', b'<svg xmlns="http://www.w3.org/2000/svg"><style>@import url(https://example.invalid/x.css);</style></svg>'),
        ('fill-url.svg', b'<svg xmlns="http://www.w3.org/2000/svg"><rect fill="url(https://example.invalid/x.svg#x)"/></svg>'),
        ('fill-escaped-url.svg', b'<svg xmlns="http://www.w3.org/2000/svg"><rect fill="u\\72l(https://example.invalid/x.svg#g)"/></svg>'),
        ('fill-comment-url.svg', b'<svg xmlns="http://www.w3.org/2000/svg"><rect fill="url(/*x*/https://example.invalid/x.svg#g)"/></svg>'),
        ('xml-stylesheet.svg', b'<?xml-stylesheet type="text/css" href="https://example.invalid/x.css"?><svg xmlns="http://www.w3.org/2000/svg"/>'),
        ('utf16-stylesheet.svg', '<?xml-stylesheet type="text/css" href="https://example.invalid/x.css"?><svg xmlns="http://www.w3.org/2000/svg"/>'.encode('utf-16')),
        ('utf16le-stylesheet.svg', '<?xml-stylesheet type="text/css" href="https://example.invalid/x.css"?><svg xmlns="http://www.w3.org/2000/svg"/>'.encode('utf-16-le')),
        ('latin1-declared.svg', b'<?xml version="1.0" encoding="ISO-8859-1"?><svg xmlns="http://www.w3.org/2000/svg"/>'),
        ('xxe.svg', b'<!DOCTYPE svg [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><svg>&xxe;</svg>'),
        ('not-svg.svg', b'<html><body>not an svg</body></html>'),
        ('fake.png', b'not-really-a-png'),
        ('bad.exe', b'MZ'),
    ],
)
def test_platform_icon_validation_rejects_unsafe_or_invalid_files(filename, payload):
    uploaded = SimpleUploadedFile(filename, payload)
    with pytest.raises(ValidationError):
        validate_platform_icon(uploaded)


@pytest.mark.django_db
def test_platform_icon_upload_and_reset_via_global_settings_form():
    gs = GlobalSettingsObject().settings
    gs.delete(PLATFORM_ICON_SETTING)
    assert DEFAULT_PLATFORM_ICON_STATIC in get_platform_icon_url(global_settings=gs)
    default_branding = get_platform_branding(global_settings=gs)
    assert default_branding['is_custom_icon'] is False
    assert DEFAULT_PLATFORM_LOGO_STATIC in default_branding['logo_url']

    # Upload a custom PNG icon through GlobalSettingsForm.
    png_file = make_raster_icon('PNG', 'custom-brand.png')
    form = GlobalSettingsForm(
        data={'anti_abuse_provider': 'disabled', 'email_vendor': 'smtp'},
        files={PLATFORM_ICON_SETTING: png_file},
    )
    assert form.is_valid(), form.errors
    form.save()

    gs = GlobalSettingsObject().settings
    stored = gs.get(PLATFORM_ICON_SETTING, as_type=str, default='')
    assert stored.startswith('file://')
    stored_path = stored.removeprefix('file://')
    assert default_storage.exists(stored_path)
    branding = get_platform_branding(global_settings=gs)
    assert branding['is_custom_icon'] is True
    assert stored_path in branding['icon_url']
    assert stored_path in branding['logo_url']

    # Rendered settings page must show the Reset to default icon control after upload.
    admin_client = create_admin_client()
    page_resp = admin_client.get(reverse('eventyay_admin:admin.global.settings'))
    assert page_resp.status_code == 200
    page_body = page_resp.content.decode('utf-8')
    assert re.search(rf"name=['\"]{PLATFORM_ICON_SETTING}-clear['\"]", page_body)
    assert 'Reset to default icon' in page_body

    # Reset to default icon via ClearableFileInput clear flag.
    reset_form = GlobalSettingsForm(
        data={
            'anti_abuse_provider': 'disabled',
            'email_vendor': 'smtp',
            f'{PLATFORM_ICON_SETTING}-clear': 'on',
        },
    )
    assert reset_form.is_valid(), reset_form.errors
    reset_form.save()

    gs = GlobalSettingsObject().settings
    assert (gs.get(PLATFORM_ICON_SETTING, as_type=str, default='') or '') == ''
    assert not default_storage.exists(stored_path)
    assert DEFAULT_PLATFORM_ICON_STATIC in get_platform_icon_url(global_settings=gs)


@pytest.mark.django_db
def test_platform_branding_renders_across_components_and_video_spa(organizer, event):
    gs = GlobalSettingsObject().settings
    gs.set(PLATFORM_NAME_SETTING, LazyI18nString({'en': 'Unified Brand', 'ar': 'منصة موحدة'}))
    gs.delete(PLATFORM_ICON_SETTING)

    client = create_admin_client()

    # Common dashboard, Platform admin settings, Startpage, and Account login (Jinja)
    navbar_brand_re = re.compile(r"class=['\"]navbar-brand-text[^'\"]*['\"][^>]*>\s*Unified Brand\s*</span>")
    for url in (
        reverse('eventyay_common:dashboard'),
        reverse('eventyay_admin:admin.global.settings'),
        reverse('presale:index'),
    ):
        resp = client.get(url)
        assert resp.status_code == 200
        body = resp.content.decode('utf-8')
        assert navbar_brand_re.search(body), f'Navbar brand text missing on {url}'
        assert 'navbar-brand-icon' in body

    # Account base (Jinja) renders configured platform branding
    jinja_env = jinja_environment(
        loader=FileSystemLoader(str(django_settings.BASE_DIR / 'jinja-templates')),
        extensions=['jinja2.ext.i18n'],
    )
    jinja_html = jinja_env.get_template('account/base.jinja').render()
    assert navbar_brand_re.search(jinja_html)

    # Common auth base renders configured platform branding
    auth_req = RequestFactory().get('/login/')
    auth_req.user = AnonymousUser()
    auth_html = render_to_string('eventyay_common/auth/base.html', request=auth_req)
    assert navbar_brand_re.search(auth_html)
    assert 'navbar-brand-icon' in auth_html

    # Talks (orga) component
    with scope(organizer=organizer, event=event):
        orga_url = reverse('orga:event.dashboard', kwargs={'organizer': organizer.slug, 'event': event.slug})
    orga_resp = client.get(orga_url)
    assert orga_resp.status_code == 200
    assert navbar_brand_re.search(orga_resp.content.decode('utf-8'))

    # Video SPA injected window.eventyay config JSON (public & organizer)
    admin_user = User.objects.get(email='branding-admin@example.com')
    for is_organizer, path in (
        (False, f'/{organizer.slug}/{event.slug}/video/'),
        (True, f'/video/event/{organizer.slug}/{event.slug}/'),
    ):
        req = RequestFactory().get(path)
        req.user = admin_user
        req.session = SimpleNamespace(session_key=None)
        req.LANGUAGE_CODE = 'ar'
        with scope(organizer=organizer, event=event):
            spa_resp = VideoSPAView.as_view(is_organizer=is_organizer)(
                req,
                organizer=organizer.slug,
                event=event.slug,
            )
        assert spa_resp.status_code == 200
        spa_html = spa_resp.content.decode('utf-8')
        marker = '<script>window.eventyay='
        start = spa_html.index(marker) + len(marker)
        end = spa_html.index('</script>', start)
        video_config = json.loads(spa_html[start:end])
        assert video_config['platformName'] == 'منصة موحدة'
        assert video_config['platformNames'] == {'en': 'Unified Brand', 'ar': 'منصة موحدة'}
        assert DEFAULT_PLATFORM_ICON_STATIC in video_config['platformIconUrl']


@pytest.mark.django_db
def test_platform_icon_decompression_bomb_raises_validation_error():
    png_file = make_raster_icon('PNG', 'bomb.png')
    with patch('eventyay.common.branding.Image.open', side_effect=Image.DecompressionBombError('too large')):
        with pytest.raises(ValidationError):
            validate_platform_icon(png_file)


@pytest.mark.django_db
def test_platform_icon_storage_and_persistence_error_handling():
    gs = GlobalSettingsObject().settings
    gs.delete(PLATFORM_ICON_SETTING)

    initial_form = GlobalSettingsForm(
        data={'anti_abuse_provider': 'disabled', 'email_vendor': 'smtp'},
        files={PLATFORM_ICON_SETTING: make_raster_icon('PNG', 'initial.png')},
    )
    assert initial_form.is_valid(), initial_form.errors
    initial_form.save()
    initial_path = GlobalSettingsObject().settings.get(PLATFORM_ICON_SETTING, as_type=str).removeprefix('file://')
    assert default_storage.exists(initial_path)

    # Storage OSError during upload keeps previous icon and reports failure.
    admin_client = create_admin_client()
    with patch('eventyay.control.forms.global_settings.default_storage.save', side_effect=OSError('disk full')):
        resp = admin_client.post(
            reverse('eventyay_admin:admin.global.settings'),
            data={
                'anti_abuse_provider': 'disabled',
                'email_vendor': 'smtp',
                PLATFORM_ICON_SETTING: make_raster_icon('PNG', 'next.png'),
            },
            follow=True,
        )
    assert resp.status_code == 200
    assert default_storage.exists(initial_path)
    assert 'could not be stored' in resp.content.decode('utf-8')

    # DB persistence failure during replacement must not delete the previously stored icon.
    replace_form = GlobalSettingsForm(
        data={'anti_abuse_provider': 'disabled', 'email_vendor': 'smtp'},
        files={PLATFORM_ICON_SETTING: make_raster_icon('PNG', 'replacement.png')},
    )
    assert replace_form.is_valid(), replace_form.errors
    with patch('eventyay.base.forms.SettingsForm.save', side_effect=OperationalError('db down')):
        with pytest.raises(OperationalError):
            replace_form.save()
    assert default_storage.exists(initial_path)
    default_storage.delete(initial_path)


@pytest.mark.django_db
@override_settings(
    CACHES={
        'default': {
            'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
            'LOCATION': 'platform-branding-cache-flush',
        }
    }
)
def test_global_settings_save_flushes_cache_after_failed_write():
    gs_obj = GlobalSettingsObject()
    gs_obj.settings.set(PLATFORM_NAME_SETTING, LazyI18nString({'en': 'Cached Old Name'}))
    gs_obj.settings.flush()
    cache.clear()
    assert get_platform_name(locale='en') == 'Cached Old Name'

    failing_form = GlobalSettingsForm(
        data={
            'anti_abuse_provider': 'disabled',
            'email_vendor': 'smtp',
            f'{PLATFORM_NAME_SETTING}_0': 'Should Not Persist',
        },
    )
    assert failing_form.is_valid(), failing_form.errors
    original_save = SettingsForm.save

    def save_then_fail(self):
        original_save(self)
        raise OperationalError('db down after write')

    with patch('eventyay.base.forms.SettingsForm.save', save_then_fail):
        with pytest.raises(OperationalError):
            failing_form.save()

    # Populate the shared cache as another worker would, then restore the leftover dirty marker.
    dirty_cache_keys.set(set())
    assert get_platform_name(locale='en') == 'Cached Old Name'
    assert cache.get(gs_obj.settings._cache_key) is not None
    dirty_cache_keys.set({gs_obj.settings._cache_key})
    success_form = GlobalSettingsForm(
        data={
            'anti_abuse_provider': 'disabled',
            'email_vendor': 'smtp',
            f'{PLATFORM_NAME_SETTING}_0': 'Fresh Saved Name',
        },
    )
    assert success_form.is_valid(), success_form.errors
    success_form.save()

    # Another worker does not share this thread's dirty marker and must read the new value from cache/DB.
    dirty_cache_keys.set(set())
    fresh_settings = GlobalSettingsObject().settings
    fresh_settings._cached_obj = None
    assert get_platform_name(locale='en', global_settings=fresh_settings) == 'Fresh Saved Name'


@pytest.mark.django_db
@pytest.mark.parametrize('exc_cls', [OperationalError, ProgrammingError])
def test_branding_database_error_fallbacks_and_recovery(exc_cls):
    gs = GlobalSettingsObject().settings
    gs.set(PLATFORM_NAME_SETTING, LazyI18nString({'en': 'Configured Name'}))

    # Error during GlobalSettingsObject() initialization
    with override_settings(INSTANCE_NAME='Fallback Instance'):
        with patch('eventyay.common.branding.GlobalSettingsObject', side_effect=exc_cls('table missing')):
            assert get_platform_name(locale='en') == 'Fallback Instance'
            assert DEFAULT_PLATFORM_ICON_STATIC in get_platform_icon_url()
            branding = get_platform_branding(locale='en')
            assert branding['name'] == 'Fallback Instance'
            assert branding['names'] == {}
            assert branding['is_custom_icon'] is False
            assert DEFAULT_PLATFORM_ICON_STATIC in branding['icon_url']
            assert DEFAULT_PLATFORM_LOGO_STATIC in branding['logo_url']

    # Error during gs.get()
    failing_gs = SimpleNamespace(get=lambda *args, **kwargs: (_ for _ in ()).throw(exc_cls('query failed')))
    with override_settings(INSTANCE_NAME=''):
        assert get_platform_name(locale='en', global_settings=failing_gs) == DEFAULT_PLATFORM_NAME
        assert DEFAULT_PLATFORM_ICON_STATIC in get_platform_icon_url(global_settings=failing_gs)

    # Subsequent successful read returns configured branding
    assert get_platform_name(locale='en') == 'Configured Name'


@pytest.mark.django_db
def test_platform_icon_rejects_oversized_dimensions_and_handles_storage_url_not_implemented():
    oversized_png = make_raster_icon('PNG', 'huge.png', size=(4097, 32))
    with pytest.raises(ValidationError):
        validate_platform_icon(oversized_png)

    gs = GlobalSettingsObject().settings
    gs.set(PLATFORM_ICON_SETTING, 'file://pub/_global/custom.png')
    try:
        with patch('eventyay.common.branding.default_storage.url', side_effect=NotImplementedError):
            assert DEFAULT_PLATFORM_ICON_STATIC in get_platform_icon_url(global_settings=gs)
            branding = get_platform_branding(global_settings=gs)
            assert DEFAULT_PLATFORM_ICON_STATIC in branding['icon_url']
            assert branding['is_custom_icon'] is False
    finally:
        gs.delete(PLATFORM_ICON_SETTING)


@pytest.mark.django_db
def test_global_settings_form_preserves_disabled_locale_translations():
    gs = GlobalSettingsObject().settings
    gs.set(PLATFORM_NAME_SETTING, LazyI18nString({'en': 'Old English', 'zz-disabled': 'Kept Translation'}))

    form = GlobalSettingsForm(
        data={
            'anti_abuse_provider': 'disabled',
            'email_vendor': 'smtp',
            f'{PLATFORM_NAME_SETTING}_0': 'New English',
        },
    )
    assert form.is_valid(), form.errors
    form.save()

    saved = GlobalSettingsObject().settings.get(PLATFORM_NAME_SETTING, as_type=LazyI18nString)
    assert saved.data.get('en') == 'New English'
    assert saved.data.get('zz-disabled') == 'Kept Translation'


@pytest.mark.django_db
def test_platform_info_language_switcher_add_and_remove_locales():
    gs = GlobalSettingsObject().settings
    gs.delete(PLATFORM_NAME_SETTING)
    gs.delete('platform_name_locales')

    # By default only the default language pill is active; others are in "+ Add language".
    initial_form = GlobalSettingsForm()
    active_codes = [code for code, _name in initial_form.platform_locale_choices]
    available_codes = [code for code, _name in initial_form.available_platform_locale_choices]
    assert active_codes == ['en']
    assert 'de' in available_codes

    admin_client = create_admin_client()
    page_resp = admin_client.get(reverse('eventyay_admin:admin.global.settings'))
    assert page_resp.status_code == 200
    body = page_resp.content.decode('utf-8')
    assert 'data-page-language-switcher' in body
    assert 'data-locales-field="platform_name_locales"' in body
    assert 'admin-pages-language-switcher.js' in body

    # Adding German via platform_name_locales persists both the active locale and translation.
    add_form = GlobalSettingsForm(
        data={
            'anti_abuse_provider': 'disabled',
            'email_vendor': 'smtp',
            'platform_name_locales': ['en', 'de'],
            f'{PLATFORM_NAME_SETTING}_0': 'OpenConf',
            f'{PLATFORM_NAME_SETTING}_1': 'OffeneKonf',
        },
    )
    assert add_form.is_valid(), add_form.errors
    add_form.save()

    saved_name = GlobalSettingsObject().settings.get(PLATFORM_NAME_SETTING, as_type=LazyI18nString)
    assert saved_name.data.get('en') == 'OpenConf'
    assert saved_name.data.get('de') == 'OffeneKonf'
    assert 'de' in [code for code, _name in GlobalSettingsForm().platform_locale_choices]

    # Removing German via PlatformBrandingLocaleRemoveView removes both the locale and its translation.
    remove_url = reverse('eventyay_admin:admin.global.settings.platform_locale.remove')
    remove_resp = admin_client.post(remove_url, data={'locale': 'de'})
    assert remove_resp.status_code == 302
    after_remove = GlobalSettingsObject().settings.get(PLATFORM_NAME_SETTING, as_type=LazyI18nString)
    assert 'de' not in (after_remove.data if isinstance(after_remove.data, dict) else {})
    assert [code for code, _name in GlobalSettingsForm().platform_locale_choices] == ['en']

    # Refuses to remove the last remaining language.
    last_resp = admin_client.post(remove_url, data={'locale': 'en'})
    assert last_resp.status_code == 302
    assert [code for code, _name in GlobalSettingsForm().platform_locale_choices] == ['en']


@pytest.mark.django_db
def test_platform_name_preserves_submitted_locale_order_after_concurrent_removal():
    gs = GlobalSettingsObject().settings
    gs.set('platform_name_locales', ['de'])
    gs.set(PLATFORM_NAME_SETTING, LazyI18nString({'de': 'Old German'}))

    # Simulate Tab A submitting [en, de] after Tab B removed 'en' from stored settings.
    form = GlobalSettingsForm(
        data={
            'anti_abuse_provider': 'disabled',
            'email_vendor': 'smtp',
            'platform_name_locales': ['en', 'de'],
            f'{PLATFORM_NAME_SETTING}_0': 'English Brand',
            f'{PLATFORM_NAME_SETTING}_1': 'Deutscher Name',
        },
    )
    assert form.is_valid(), form.errors
    form.save()

    saved = GlobalSettingsObject().settings.get(PLATFORM_NAME_SETTING, as_type=LazyI18nString)
    assert saved.data.get('en') == 'English Brand'
    assert saved.data.get('de') == 'Deutscher Name'

    # Simulate Tab A submitting only ['en'] after Tab B concurrently added 'de'.
    tab_a_form = GlobalSettingsForm(
        data={
            'anti_abuse_provider': 'disabled',
            'email_vendor': 'smtp',
            'platform_name_locales': ['en'],
            f'{PLATFORM_NAME_SETTING}_0': 'Updated English',
        },
    )
    assert tab_a_form.is_valid(), tab_a_form.errors
    tab_a_form.save()

    after_tab_a = GlobalSettingsObject().settings.get(PLATFORM_NAME_SETTING, as_type=LazyI18nString)
    assert after_tab_a.data.get('en') == 'Updated English'
    assert after_tab_a.data.get('de') == 'Deutscher Name'
    assert 'de' in [code for code, _name in GlobalSettingsForm().platform_locale_choices]


@pytest.mark.django_db
def test_platform_icon_clear_checkbox_stays_checked_on_invalid_submit():
    upload_form = GlobalSettingsForm(
        data={'anti_abuse_provider': 'disabled', 'email_vendor': 'smtp'},
        files={PLATFORM_ICON_SETTING: make_raster_icon('PNG', 'brand.png')},
    )
    assert upload_form.is_valid(), upload_form.errors
    upload_form.save()

    # Submit with reset checked but an invalid required field so the bound form re-renders.
    invalid_form = GlobalSettingsForm(
        data={
            'anti_abuse_provider': 'not-a-valid-provider',
            'email_vendor': 'smtp',
            f'{PLATFORM_ICON_SETTING}-clear': 'on',
        },
    )
    assert not invalid_form.is_valid()
    rendered = str(invalid_form[PLATFORM_ICON_SETTING])
    assert 'checked' in rendered


@pytest.mark.django_db
def test_auth_logo_uses_default_wordmark_unless_custom_icon():
    gs = GlobalSettingsObject().settings
    gs.delete(PLATFORM_ICON_SETTING)

    client = Client()
    login_resp = client.get(reverse('auth.login'))
    assert login_resp.status_code == 200
    login_body = login_resp.content.decode('utf-8')
    logo_match = re.search(r"<img[^>]*class=['\"]logo['\"][^>]*>", login_body)
    assert logo_match, 'Auth logo image missing'
    assert DEFAULT_PLATFORM_LOGO_STATIC in logo_match.group(0)
    assert DEFAULT_PLATFORM_ICON_STATIC not in logo_match.group(0)

    upload_form = GlobalSettingsForm(
        data={'anti_abuse_provider': 'disabled', 'email_vendor': 'smtp'},
        files={PLATFORM_ICON_SETTING: make_raster_icon('PNG', 'auth-logo.png')},
    )
    assert upload_form.is_valid(), upload_form.errors
    upload_form.save()
    stored_path = GlobalSettingsObject().settings.get(PLATFORM_ICON_SETTING, as_type=str).removeprefix('file://')

    custom_resp = client.get(reverse('auth.login'))
    custom_body = custom_resp.content.decode('utf-8')
    custom_logo = re.search(r"<img[^>]*class=['\"]logo['\"][^>]*>", custom_body)
    assert custom_logo, 'Auth logo image missing after custom upload'
    assert stored_path in custom_logo.group(0)
    default_storage.delete(stored_path)
    GlobalSettingsObject().settings.delete(PLATFORM_ICON_SETTING)


@pytest.mark.django_db
def test_orga_meta_quotes_configurable_platform_name(organizer, event):
    gs = GlobalSettingsObject().settings
    gs.set(PLATFORM_NAME_SETTING, LazyI18nString({'en': 'Open Conference'}))

    client = create_admin_client()
    with scope(organizer=organizer, event=event):
        orga_url = reverse('orga:event.dashboard', kwargs={'organizer': organizer.slug, 'event': event.slug})
    response = client.get(orga_url)
    assert response.status_code == 200
    body = response.content.decode('utf-8')
    assert 'content="Open Conference"' in body
    assert 'content=Open Conference' not in body


@pytest.mark.django_db
def test_platform_name_locales_default_follows_language_code():
    gs = GlobalSettingsObject().settings
    gs.delete(PLATFORM_NAME_SETTING)
    gs.delete('platform_name_locales')

    with override_settings(LANGUAGE_CODE='de'):
        active_codes = [code for code, _name in GlobalSettingsForm().platform_locale_choices]
    assert active_codes == ['de']


@pytest.mark.django_db
def test_platform_branding_is_cached_on_request():
    request = RequestFactory().get('/')
    request.LANGUAGE_CODE = 'en'
    first = get_platform_branding_for_request(request)
    second = get_platform_branding_for_request(request)
    assert first is second


@pytest.mark.django_db
def test_platform_icon_keeps_localized_file_wrapper():
    client = create_admin_client()
    response = client.get(reverse('eventyay_admin:admin.global.settings'))
    assert response.status_code == 200
    body = response.content.decode('utf-8')
    icon_input = re.search(r"<input[^>]*name=['\"]platform_icon['\"][^>]*>", body)
    social_input = re.search(r"<input[^>]*name=['\"]seo_social_image['\"][^>]*>", body)
    assert icon_input, 'Platform icon input missing'
    assert social_input, 'Social image input missing'
    assert 'data-choose-file-label' in icon_input.group(0)
    assert 'data-eventyay-file-wrapper' not in icon_input.group(0)
    assert 'data-eventyay-file-wrapper' in social_input.group(0)


def test_video_app_bar_resolves_localized_platform_name_from_injected_map():
    source = (
        Path(__file__).resolve().parents[2] / 'eventyay' / 'webapp' / 'video' / 'src' / 'components' / 'AppBar.vue'
    ).read_text(encoding='utf-8')
    assert 'window.eventyay.platformNames' in source
    assert 'currentLanguage.value' in source
    assert 'Object.values(names).find(Boolean)' in source
    assert 'window.eventyay.platformDefaultLocale' in source
