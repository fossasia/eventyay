import json
import zipfile
from datetime import timedelta

import pytest
from django.test import override_settings
from django.urls import reverse
from django.utils.timezone import now

from eventyay.base.models import CachedFile
from eventyay.base.services.shredder import export, shred
from eventyay.base.shredder import ShredError


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_shredder_start_shows_status_panel_after_shredding(organizer_client, event):
    event.live = False
    event.date_from = now() - timedelta(days=60)
    event.date_to = now() - timedelta(days=59)
    event.save()
    session = organizer_client.session
    session['eventyay_auth_login_time'] = now().timestamp()
    session.save()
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
    event.live = False
    event.date_from = now() - timedelta(days=60)
    event.date_to = now() - timedelta(days=59)
    event.save()
    session = organizer_client.session
    session['eventyay_auth_login_time'] = now().timestamp()
    session.save()
    url = reverse('control:event.shredder.export', kwargs={'organizer': event.organizer.slug, 'event': event.slug})

    response = organizer_client.post(url, {}, follow=True)

    assert 'Please select at least one kind of data to shred.' in response.content.decode()


@pytest.mark.django_db
def test_shred_task_rejects_an_empty_selection(event):
    event.live = False
    event.date_from = now() - timedelta(days=60)
    event.date_to = now() - timedelta(days=59)
    event.save()
    cached_file = CachedFile.objects.get(pk=export.apply(args=(event.id, [], None)).result)
    code = json.loads(zipfile.ZipFile(cached_file.file.file).read('index.json'))['confirm_code']

    with pytest.raises(ShredError):
        shred.apply(args=(event.id, str(cached_file.pk), code), throw=True)
