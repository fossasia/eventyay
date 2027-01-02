import copy
import uuid

import pytest

from eventyay.base.models import CachedFile

SAMPLE_EXPORTER_CONFIG = {
    'identifier': 'orderlist',
    'verbose_name': 'Orders',
    'input_parameters': [
        {
            'name': '_format',
            'required': True,
            'choices': [
                'xlsx',
                'orders:default',
                'orders:excel',
                'orders:semicolon',
                'positions:default',
                'positions:excel',
                'positions:semicolon',
                'fees:default',
                'fees:excel',
                'fees:semicolon',
            ],
        },
        {'name': 'paid_only', 'required': False},
        {'name': 'approval_pending_only', 'required': False},
        {'name': 'include_payment_amounts', 'required': False},
        {'name': 'group_multiple_choice', 'required': False},
        {'name': 'date_from', 'required': False},
        {'name': 'date_to', 'required': False},
        {'name': 'event_date_from', 'required': False},
        {'name': 'event_date_to', 'required': False},
    ],
}


@pytest.mark.django_db
def test_event_list(token_client, organizer, event):
    event.has_subevents = True
    event.save()
    c = copy.deepcopy(SAMPLE_EXPORTER_CONFIG)
    resp = token_client.get('/api/v1/organizers/{}/events/{}/exporters/'.format(organizer.slug, event.slug))
    assert resp.status_code == 200
    assert c in resp.data['results']

    resp = token_client.get('/api/v1/organizers/{}/events/{}/exporters/orderlist/'.format(organizer.slug, event.slug))
    assert resp.status_code == 200
    assert c == resp.data


@pytest.mark.django_db
def test_org_list(token_client, organizer, event):
    c = copy.deepcopy(SAMPLE_EXPORTER_CONFIG)
    c['input_parameters'].insert(0, {'name': 'events', 'required': True})
    resp = token_client.get('/api/v1/organizers/{}/exporters/'.format(organizer.slug))
    assert resp.status_code == 200
    assert c in resp.data['results']
    resp = token_client.get('/api/v1/organizers/{}/exporters/orderlist/'.format(organizer.slug))
    assert resp.status_code == 200
    assert c == resp.data


@pytest.mark.django_db
def test_event_validate(token_client, organizer, team, event):
    resp = token_client.post(
        '/api/v1/organizers/{}/events/{}/exporters/orderlist/run/'.format(organizer.slug, event.slug),
        data={},
        format='json',
    )
    assert resp.status_code == 400
    assert resp.data == {'_format': ['This field is required.']}

    resp = token_client.post(
        '/api/v1/organizers/{}/events/{}/exporters/orderlist/run/'.format(organizer.slug, event.slug),
        data={
            '_format': 'FOOBAR',
        },
        format='json',
    )
    assert resp.status_code == 400
    assert resp.data == {'_format': ['"FOOBAR" is not a valid choice.']}


@pytest.mark.django_db
def test_org_validate_events(token_client, organizer, team, event):
    resp = token_client.post(
        '/api/v1/organizers/{}/exporters/orderlist/run/'.format(organizer.slug),
        data={
            '_format': 'xlsx',
        },
        format='json',
    )
    assert resp.status_code == 400
    assert resp.data == {'events': ['This list may not be empty.']}

    resp = token_client.post(
        '/api/v1/organizers/{}/exporters/orderlist/run/'.format(organizer.slug),
        data={'_format': 'xlsx', 'events': ['nonexisting']},
        format='json',
    )
    assert resp.status_code == 400
    assert resp.data == {'events': ['Object with slug=nonexisting does not exist.']}

    resp = token_client.post(
        '/api/v1/organizers/{}/exporters/orderlist/run/'.format(organizer.slug),
        data={'events': [event.slug], '_format': 'xlsx'},
        format='json',
    )
    assert resp.status_code == 202

    team.all_events = False
    team.save()

    resp = token_client.post(
        '/api/v1/organizers/{}/exporters/orderlist/run/'.format(organizer.slug),
        data={'_format': 'xlsx', 'events': [event.slug]},
        format='json',
    )
    assert resp.status_code == 400
    assert resp.data == {'events': [f'Object with slug={event.slug} does not exist.']}


@pytest.mark.django_db(transaction=True)
def test_run_success(token_client, organizer, team, event):
    resp = token_client.post(
        '/api/v1/organizers/{}/events/{}/exporters/orderlist/run/'.format(organizer.slug, event.slug),
        data={
            '_format': 'xlsx',
        },
        format='json',
    )
    assert resp.status_code == 202
    assert 'download' in resp.data


@pytest.mark.django_db
def test_download_nonexisting(token_client, organizer, team, event):
    resp = token_client.get(
        '/api/v1/organizers/{}/events/{}/exporters/orderlist/download/{}/{}/'.format(
            organizer.slug, event.slug, uuid.uuid4(), uuid.uuid4()
        )
    )
    assert resp.status_code == 404


@pytest.mark.django_db
def test_gone_without_celery(token_client, organizer, team, event, settings):
    settings.HAS_CELERY = False
    task_id = uuid.uuid4()
    token = team.tokens.get()
    cf = CachedFile.objects.create(
        web_download=False,
        session_key=f'exporters-api-TeamAPIToken-{token.pk}-event-{event.pk}:{task_id}',
    )
    resp = token_client.get(
        '/api/v1/organizers/{}/events/{}/exporters/orderlist/download/{}/{}/'.format(
            organizer.slug, event.slug, task_id, cf.id
        )
    )
    assert resp.status_code == 410
