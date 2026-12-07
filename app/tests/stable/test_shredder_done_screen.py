import json
import uuid
import zipfile
from datetime import timedelta

import pytest
from django.test import override_settings
from django.urls import reverse
from django.utils.timezone import now

from eventyay.base.models import CachedFile
from eventyay.base.services.shredder import export, shred
from eventyay.base.shredder import ShredError
from eventyay.control.views.shredder import ShredDoView


def _prepare_shred_event(organizer_client, event):
    event.live = False
    event.date_from = now() - timedelta(days=60)
    event.date_to = now() - timedelta(days=59)
    event.save()
    session = organizer_client.session
    session['eventyay_auth_login_time'] = now().timestamp()
    session.save()


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_shredder_start_shows_status_panel_after_shredding(organizer_client, event):
    _prepare_shred_event(organizer_client, event)
    url = reverse('control:event.shredder.start', kwargs={'organizer': event.organizer.slug, 'event': event.slug})

    done = organizer_client.get(url + '?done=attendee_info,bogus')
    assert done.status_code == 200
    content = done.content.decode()
    assert 'Shredding status' in content
    assert 'Back to the danger zone' in content
    # The unified Home / Tickets / Talks / Videos navigation, not the ticketing sidebar.
    assert 'Message center' not in content
    assert 'Attendee info' in content
    assert 'name="shredder"' not in content

    fresh = organizer_client.get(url)
    assert 'Shredding status' not in fresh.content.decode()
    assert 'name="shredder"' in fresh.content.decode()


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_shredder_export_requires_a_selection(organizer_client, event):
    _prepare_shred_event(organizer_client, event)
    url = reverse('control:event.shredder.export', kwargs={'organizer': event.organizer.slug, 'event': event.slug})

    response = organizer_client.post(url, {}, follow=True)

    assert 'Please select at least one kind of data to shred.' in response.content.decode()


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_shred_task_rejects_an_empty_selection(event):
    event.live = False
    event.date_from = now() - timedelta(days=60)
    event.date_to = now() - timedelta(days=59)
    event.save()
    cached_file = CachedFile.objects.get(pk=export.apply(args=(event.id, [], None)).result)
    code = json.loads(zipfile.ZipFile(cached_file.file.file).read('index.json'))['confirm_code']

    with pytest.raises(ShredError):
        shred.apply(args=(event.id, str(cached_file.pk), code), throw=True)


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver', CELERY_TASK_ALWAYS_EAGER=True)
def test_shredder_ajax_flow_reaches_done_screen_and_handles_errors(organizer_client, event):
    _prepare_shred_event(organizer_client, event)

    export_url = reverse(
        'control:event.shredder.export', kwargs={'organizer': event.organizer.slug, 'event': event.slug}
    )
    export_resp = organizer_client.post(export_url, {'shredder': 'attendee_info', 'ajax': '1'})
    assert export_resp.status_code == 200
    export_data = export_resp.json()
    assert export_data['ready'] is True
    assert export_data['success'] is True

    download_url = export_data['redirect']
    download_resp = organizer_client.get(download_url)
    assert download_resp.status_code == 200
    file_id = download_url.rstrip('/').split('/')[-1]

    shred_url = reverse('control:event.shredder.shred', kwargs={'organizer': event.organizer.slug, 'event': event.slug})
    # Wrong slug returns to the download page with an error message instead of 500ing.
    wrong_slug_resp = organizer_client.post(shred_url, {'slug': 'wrong-slug', 'file': file_id, 'ajax': '1'})
    assert wrong_slug_resp.status_code == 200
    wrong_slug_data = wrong_slug_resp.json()
    assert wrong_slug_data['success'] is False
    assert wrong_slug_data['redirect'] == download_url

    shred_resp = organizer_client.post(shred_url, {'slug': event.slug, 'file': file_id, 'ajax': '1'})
    assert shred_resp.status_code == 200
    shred_data = shred_resp.json()
    assert shred_data['ready'] is True
    assert shred_data['success'] is True
    assert shred_data['redirect'].endswith('/shredder/?done=attendee_info')

    done_resp = organizer_client.get(shred_data['redirect'])
    assert done_resp.status_code == 200
    assert 'Shredding status' in done_resp.content.decode()
    assert 'Attendee info' in done_resp.content.decode()


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_shredder_download_missing_file_redirects_to_start(organizer_client, event):
    _prepare_shred_event(organizer_client, event)
    missing_url = reverse(
        'control:event.shredder.download',
        kwargs={'organizer': event.organizer.slug, 'event': event.slug, 'file': str(uuid.uuid4())},
    )
    response = organizer_client.get(missing_url, follow=True)
    assert response.status_code == 200
    assert 'The download file could no longer be found on the server' in response.content.decode()


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_shred_do_view_check_url_and_error_url_preserve_file(rf, event):
    cached_file = CachedFile.objects.create(filename='test.zip', type='application/zip')
    req = rf.post('/', {'file': str(cached_file.pk)})
    req.event = event
    req.organizer = event.organizer
    view = ShredDoView()
    view.request = req

    check_url = view.get_check_url('task-123', True)
    assert f'file={cached_file.pk}' in check_url
    assert view.get_error_url() == reverse(
        'control:event.shredder.download',
        kwargs={'organizer': event.organizer.slug, 'event': event.slug, 'file': str(cached_file.pk)},
    )

    get_req = rf.get('/', {'async_id': 'task-123', 'ajax': '1', 'file': str(cached_file.pk)})
    get_req.event = event
    get_req.organizer = event.organizer
    view.request = get_req
    assert view.get_error_url() == reverse(
        'control:event.shredder.download',
        kwargs={'organizer': event.organizer.slug, 'event': event.slug, 'file': str(cached_file.pk)},
    )

    missing_req = rf.get('/', {'async_id': 'task-123', 'ajax': '1'})
    missing_req.event = event
    missing_req.organizer = event.organizer
    view.request = missing_req
    assert view.get_error_url() == reverse(
        'control:event.shredder.start',
        kwargs={'organizer': event.organizer.slug, 'event': event.slug},
    )


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_event_settings_loads_danger_zone_navigation_script(organizer_client, event):
    url = reverse('eventyay_common:event.update', kwargs={'organizer': event.organizer.slug, 'event': event.slug})
    response = organizer_client.get(url)
    assert response.status_code == 200
    content = response.content.decode()
    assert 'id="danger-zone-tab"' in content
    assert 'eventyay-common/js/danger-zone-navigation.js' in content
