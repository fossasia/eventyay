import time
from datetime import timedelta
from pathlib import Path

import pytest
from django.test import override_settings
from django.urls import reverse
from django.utils.timezone import now

from eventyay.base.models import User
from eventyay.base.services.organizer_creation import create_core_team

APP_DIR = Path(__file__).resolve().parents[2]
STATIC_DIR = APP_DIR / 'eventyay' / 'static'
PAGE_SETTINGS = {
    'SITE_URL': 'https://testserver',
    'COMPRESS_ENABLED': False,
    'COMPRESS_OFFLINE': False,
    'COMPRESS_PRECOMPILERS': (),
}


def read_static(*parts: str) -> str:
    return (STATIC_DIR.joinpath(*parts)).read_text(encoding='utf-8')


def page_content(client, url: str) -> str:
    response = client.get(url)
    assert response.status_code == 200
    return response.content.decode()


def assert_guard_assets(content: str) -> None:
    assert 'are-you-sure/jquery.are-you-sure.js' not in content
    assert 'common/js/formTools.js' in content


@pytest.mark.django_db
@override_settings(**PAGE_SETTINGS)
def test_control_and_common_pages_drop_native_leave_site_script(organizer_client, organizer, event):
    control_url = reverse('control:event.settings', kwargs={'organizer': organizer.slug, 'event': event.slug})
    common_url = reverse('eventyay_common:event.update', kwargs={'organizer': organizer.slug, 'event': event.slug})

    for url in (control_url, common_url):
        content = page_content(organizer_client, url)
        assert_guard_assets(content)
        assert 'pretix-confirm-dialog' in content


@pytest.mark.django_db
@override_settings(**PAGE_SETTINGS)
def test_orga_settings_page_loads_form_tools_without_native_leave_site_script(organizer_client, organizer, event):
    url = reverse('orga:settings.event.view', kwargs={'organizer': organizer.slug, 'event': event.slug})
    content = page_content(organizer_client, url)
    assert_guard_assets(content)
    assert 'orga-confirm-dialog' in content


@pytest.mark.django_db
@override_settings(**PAGE_SETTINGS)
def test_cfp_reset_page_loads_form_tools_without_native_leave_site_script(client, event):
    event.is_public = True
    event.talks_published = True
    event.save()
    url = reverse('cfp:event.reset', kwargs={'organizer': event.organizer.slug, 'event': event.slug})
    assert_guard_assets(page_content(client, url))


@pytest.mark.django_db
@override_settings(**PAGE_SETTINGS)
def test_anonymize_page_keeps_download_and_confirmation_forms(client, organizer, event):
    owner = User.objects.create_user('owner@example.com', 'owner')
    create_core_team(organizer, owner)
    event.date_from = event.date_to = now() - timedelta(days=30)
    event.live = False
    event.save()
    client.force_login(owner)
    session = client.session
    session['eventyay_auth_login_time'] = int(time.time())
    session.save()
    url = reverse('control:event.anonymize', kwargs={'organizer': organizer.slug, 'event': event.slug})
    content = page_content(client, url)
    assert 'data-asynctask-download' in content
    assert 'name="invoices_downloaded"' in content
    assert_guard_assets(content)


@pytest.mark.django_db
@override_settings(**PAGE_SETTINGS)
def test_teams_permissions_page_keeps_save_form_and_confirm_dialog(organizer_client, organizer, team):
    url = reverse('eventyay_common:organizer.teams', kwargs={'organizer': organizer.slug})
    content = page_content(organizer_client, url)
    assert_guard_assets(content)
    assert 'method="post"' in content
    assert 'pretix-confirm-dialog' in content
    assert 'team-permissions-form' in content
    assert 'team-members-form' in content
    assert 'team-token-form' in content
    teams_js = read_static('eventyay-common', 'js', 'organizerTeams.js')
    assert "data.message?.level !== 'error'" in teams_js
    assert 'guard.rebind()' in teams_js


@pytest.mark.django_db
@override_settings(**PAGE_SETTINGS)
def test_event_settings_keep_danger_zone_without_legacy_navigation_script(organizer_client, organizer, event):
    url = reverse('eventyay_common:event.update', kwargs={'organizer': organizer.slug, 'event': event.slug})
    content = page_content(organizer_client, url)
    assert 'id="danger-zone-tab"' in content
    assert 'eventyay-common/js/danger-zone-navigation.js' not in content
    assert 'Delete' in content
    assert 'name="locale"' in content
    assert 'class="language-form"' in content


def test_native_unsaved_change_handlers_are_removed_from_shared_scripts():
    form_tools = read_static('common', 'js', 'formTools.js')
    main_js = read_static('pretixcontrol', 'js', 'ui', 'main.js')
    editor_js = read_static('pretixcontrol', 'js', 'ui', 'editor.js')
    async_js = read_static('pretixbase', 'js', 'asynctask.js')
    autosave_js = read_static('cfp', 'js', 'formAutoSave.js')
    bulk_refund_js = read_static('pretixcontrol', 'js', 'bulk-refund.js')

    assert 'beforeunload' not in form_tools
    assert 'areYouSure' not in main_js
    assert 'onbeforeunload' not in editor_js
    assert 'are-you-sure' not in async_js
    assert "window.addEventListener('beforeunload', saveFormData)" in autosave_js
    assert "window.addEventListener('beforeunload'" in bulk_refund_js
    assert 'initUnsavedChangesGuard' in form_tools
    assert "gettext('You have unsaved changes!')" in form_tools
    assert not (STATIC_DIR / 'are-you-sure' / 'jquery.are-you-sure.js').exists()
    assert not (STATIC_DIR / 'eventyay-common' / 'js' / 'danger-zone-navigation.js').exists()


def test_admin_global_settings_excludes_test_email_form_from_unsaved_guard():
    template = (APP_DIR / 'eventyay' / 'control' / 'templates' / 'pretixcontrol' / 'global_settings.html').read_text(
        encoding='utf-8'
    )
    assert 'id="admin-test-email-form"' in template
    assert 'data-unsaved-ignore' in template


def test_unsaved_changes_guard_ignores_download_filter_and_locale_forms():
    form_tools = read_static('common', 'js', 'formTools.js')
    assert "form.hasAttribute('data-asynctask-download')" in form_tools
    assert "form.classList.contains('advanced-filter-post-form')" in form_tools
    assert "form.classList.contains('language-form')" in form_tools
    assert "form.classList.contains('submission-bulk-form')" in form_tools
    assert "form.hasAttribute('data-unsaved-ignore')" in form_tools
    assert "form.querySelector('[name=\"locale\"]')" not in form_tools
    assert 'batch-select-checkbox' in form_tools
    assert 'data-toggle' in form_tools
    assert 'tooltip' not in form_tools.split('UNSAVED_IGNORE_TOGGLES')[1].split(']')[0]
    assert "scheme.startsWith('data:')" in form_tools
    assert "scheme.startsWith('vbscript:')" in form_tools
    assert 'event.stopPropagation()' in form_tools
    assert "return `id:${form.id}`" in form_tools
