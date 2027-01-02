from pathlib import Path

import pytest
from django.template import Context, Template
from django.utils import translation

from eventyay.base.models.privacy import ConsentCategory, ConsentProvider, ThirdPartyService
from eventyay.base.settings import GlobalSettingsObject
from eventyay.base.templatetags.privacy_consent import build_consent_config


def _configure_klaro(**overrides):
    gs = GlobalSettingsObject()
    gs.settings.set('privacy_consent_provider', ConsentProvider.KLARO)
    gs.settings.set('privacy_policy_url', 'https://example.org/privacy')
    gs.settings.set('privacy_cookie_policy_url', 'https://example.org/cookies')
    gs.settings.set('privacy_terms_url', 'https://example.org/terms')
    for key, value in overrides.items():
        gs.settings.set(key, value)
    return gs


@pytest.mark.django_db
def test_klaro_config_includes_i18n_and_legal_links():
    _configure_klaro(privacy_category_analytics_enabled=True)
    with translation.override('de'):
        config = build_consent_config()

    assert config is not None
    assert config['lang'] == 'de'
    assert config['mustConsent'] is False
    assert config['acceptAll'] is True
    assert config['hideDeclineAll'] is False
    assert 'de' in config['translations']
    assert set(config['translations']['de']['purposes'].keys()) == {
        category.value for category in ConsentCategory
    }
    labels = {entry['label']: entry['url'] for entry in config['eventyayLegalLinks']}
    assert 'https://example.org/cookies' in labels.values()
    assert 'https://example.org/terms' in labels.values()
    assert config['privacyPolicy'] == 'https://example.org/privacy'


@pytest.mark.django_db
def test_terms_url_rejects_non_http_schemes():
    _configure_klaro(privacy_terms_url='javascript:alert(1)')
    config = build_consent_config()
    urls = [entry['url'] for entry in config.get('eventyayLegalLinks', [])]
    assert 'javascript:alert(1)' not in urls


@pytest.mark.django_db
def test_consent_script_blocks_published_optional_service():
    _configure_klaro(privacy_category_analytics_enabled=True)
    ThirdPartyService.objects.create(
        name='google-analytics',
        title='Google Analytics',
        category=ConsentCategory.ANALYTICS,
        enabled=True,
    )
    rendered = Template(
        "{% load privacy_consent %}{% consent_script 'google-analytics' 'https://example.org/ga.js' %}"
    ).render(Context({}))

    assert 'type="text/plain"' in rendered
    assert 'data-type="application/javascript"' in rendered
    assert 'data-name="google-analytics"' in rendered
    assert 'data-src="https://example.org/ga.js"' in rendered


@pytest.mark.django_db
def test_consent_script_renders_directly_when_necessary_or_disabled():
    _configure_klaro(privacy_category_analytics_enabled=True)
    ThirdPartyService.objects.create(
        name='stripe',
        title='Stripe',
        category=ConsentCategory.NECESSARY,
        enabled=True,
    )
    tpl = Template("{% load privacy_consent %}{% consent_script 'stripe' 'https://example.org/stripe.js' %}")
    necessary_html = tpl.render(Context({}))
    assert 'type="text/plain"' not in necessary_html
    assert 'src="https://example.org/stripe.js"' in necessary_html

    gs = GlobalSettingsObject()
    gs.settings.set('privacy_consent_provider', ConsentProvider.DISABLED)
    disabled_html = Template(
        "{% load privacy_consent %}{% consent_script 'unregistered' 'https://example.org/other.js' %}"
    ).render(Context({}))
    assert 'type="text/plain"' not in disabled_html
    assert 'src="https://example.org/other.js"' in disabled_html


@pytest.mark.django_db
def test_consent_script_rejects_javascript_src():
    _configure_klaro(privacy_category_analytics_enabled=True)
    ThirdPartyService.objects.create(
        name='tracker',
        title='Tracker',
        category=ConsentCategory.ANALYTICS,
        enabled=True,
    )
    rendered = Template(
        "{% load privacy_consent %}{% consent_script 'tracker' 'javascript:alert(1)' %}"
    ).render(Context({}))
    assert 'javascript:' not in rendered
    assert rendered.strip() == ''


@pytest.mark.django_db
def test_footer_links_renders_all_legal_links_in_klaro_mode():
    _configure_klaro()
    rendered = Template('{% include "eventyay/privacy/footer_links.html" %}').render(Context({}))

    assert 'data-privacy-settings' in rendered
    assert 'Privacy settings' in rendered
    assert 'Privacy Policy' in rendered
    assert 'Cookie Policy' in rendered
    assert 'Terms of Service' in rendered
    assert rendered.count('core-footer-link') >= 4


@pytest.mark.django_db
def test_footer_links_hidden_when_disabled():
    gs = GlobalSettingsObject()
    gs.settings.set('privacy_consent_provider', ConsentProvider.DISABLED)
    rendered = Template('{% include "eventyay/privacy/footer_links.html" %}').render(Context({}))
    assert 'data-privacy-settings' not in rendered


@pytest.mark.django_db
def test_consent_embed_preserves_frame_attributes_when_blocked_and_allowed():
    _configure_klaro(privacy_category_embed_enabled=True)
    ThirdPartyService.objects.create(
        name='zoom',
        title='Zoom',
        category=ConsentCategory.EMBED,
        enabled=True,
    )
    tpl = Template(
        "{% load privacy_consent %}"
        "{% consent_embed 'zoom' 'https://zoom.us/wc/123' title='Zoom meeting' "
        "frame_id='zoom-embedded-frame' frame_class='zoom-embedded-frame' allow='camera *' %}"
    )
    blocked_html = tpl.render(Context({}))
    assert 'data-consent-embed="zoom"' in blocked_html
    assert 'data-consent-frame-id="zoom-embedded-frame"' in blocked_html
    assert 'data-consent-frame-class="zoom-embedded-frame"' in blocked_html
    assert 'data-consent-allow="camera *"' in blocked_html

    gs = GlobalSettingsObject()
    gs.settings.set('privacy_consent_provider', ConsentProvider.DISABLED)
    allowed_html = tpl.render(Context({}))
    assert '<iframe' in allowed_html
    assert 'id="zoom-embedded-frame"' in allowed_html
    assert 'class="zoom-embedded-frame"' in allowed_html
    assert 'allow="camera *"' in allowed_html


def test_consent_css_uses_eventyay_design_tokens():
    css_path = (
        Path(__file__).resolve().parents[2]
        / 'eventyay'
        / 'static'
        / 'eventyay'
        / 'css'
        / 'privacy'
        / 'consent.css'
    )
    css = css_path.read_text(encoding='utf-8')
    assert 'var(--color-primary, #2185d0)' in css
    assert '.cookie-notice' in css
    assert '.cookie-modal' in css
    assert '.consent-embed-placeholder' in css
    assert 'z-index: 1250' in css


def test_base_templates_include_consent_layer_and_footer_links():
    eventyay_dir = Path(__file__).resolve().parents[2] / 'eventyay'
    for rel_path in (
        'common/templates/common/base.html',
        'eventyay_common/templates/eventyay_common/base.html',
        'control/templates/pretixcontrol/base.html',
        'common/templates/common/includes/core_footer.html',
    ):
        content = (eventyay_dir / rel_path).read_text(encoding='utf-8')
        assert 'eventyay/privacy/consent.html' in content, rel_path
        assert 'eventyay/privacy/footer_links.html' in content, rel_path

    presale_base = (eventyay_dir / 'presale/templates/pretixpresale/base.html').read_text(encoding='utf-8')
    presale_footer = (eventyay_dir / 'presale/templates/pretixpresale/base_footer.html').read_text(encoding='utf-8')
    assert 'eventyay/privacy/consent.html' in presale_base
    assert 'eventyay/privacy/footer_links.html' in presale_footer
