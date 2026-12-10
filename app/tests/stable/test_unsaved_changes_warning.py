from pathlib import Path

import pytest
from django.test import override_settings
from django.urls import reverse

APP_DIR = Path(__file__).resolve().parents[2] / "eventyay"
FORM_TOOLS_JS = APP_DIR / "static" / "common" / "js" / "formTools.js"
ASYNCTASK_JS = APP_DIR / "static" / "pretixbase" / "js" / "asynctask.js"


# Compressor removes the individual <script> tags, so the include is only
# visible in the rendered page with compression off.
@pytest.mark.django_db
@override_settings(SITE_URL="https://testserver", COMPRESS_ENABLED=False)
def test_event_settings_loads_unsaved_changes_detector(organizer_client, event):
    url = reverse(
        "eventyay_common:event.update",
        kwargs={"organizer": event.organizer.slug, "event": event.slug},
    )
    response = organizer_client.get(url)
    assert response.status_code == 200
    content = response.content.decode()
    assert "common/js/formTools.js" in content
    # The old plugin warned about script-made field changes.
    assert "are-you-sure" not in content


def test_are_you_sure_plugin_is_removed():
    assert not (APP_DIR / "static" / "are-you-sure" / "jquery.are-you-sure.js").exists()
    assert "are-you-sure" not in FORM_TOOLS_JS.read_text()


def test_detector_has_single_baseline_code_path():
    source = FORM_TOOLS_JS.read_text()
    # One baseline function, one unload handler and one save path.
    assert source.count("const takeBaseline = ") == 1
    assert source.count("const isDirty = ") == 1
    assert source.count("window.addEventListener('beforeunload', handleUnload)") == 1
    # Danger-zone links must be able to accept the current values.
    assert "window.eventyayFormChanges = { markClean: markFormSaved }" in source


def test_detector_ignores_disabled_fields():
    # A disabled field is not submitted, so it cannot carry a change.
    assert "if (element.matches(':disabled')) return" in FORM_TOOLS_JS.read_text()


def test_failed_async_save_warns_again():
    # A failed AJAX save keeps the form, so its old values stay unsaved.
    assert "eventyay:asynctask-failed" in FORM_TOOLS_JS.read_text()
    source = ASYNCTASK_JS.read_text()
    # Both the POST error and the polling error restore the warning.
    assert source.count("_notify_unsaved_changes_failed();") == 2
    # An offline poll has no body, so it must not replace the page.
    assert "var respdom = responseText ? $(responseText) : $();" in source
    assert "respdom.filter('form').length > 0" in source
    # The server form from a failed save echoes values that were never saved.
    assert "failedSaveState" in FORM_TOOLS_JS.read_text()
