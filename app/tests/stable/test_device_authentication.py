import pytest
from django_scopes import scope

from eventyay.base.models import Device


DETAILS = {
    'hardware_brand': 'Samsung',
    'hardware_model': 'Galaxy S',
    'software_brand': 'Check-in',
    'software_version': '4.0.0',
}


@pytest.mark.usefixtures('allow_all_entitlements')
def test_device_initialization_rotation_and_revocation(client, organizer):
    with scope(organizer=organizer):
        device = Device.objects.create(name='Desk', organizer=organizer, all_events=True)
        payload = {**DETAILS, 'token': device.initialization_token}
        response = client.post('/api/v1/device/initialize', payload)
        assert response.status_code == 200
        data = response.json()
        device.refresh_from_db()
        assert device.initialized and device.api_token
        assert data['api_token'] == device.api_token
        assert data['device_id'] == device.device_id
        assert data['unique_serial'] == device.unique_serial
        assert data['name'] == device.name
        assert data['organizer'] == organizer.slug

        retry = client.post('/api/v1/device/initialize', payload)
        assert retry.status_code == 400
        assert retry.json() == {'token': ['This initialization token has already been used.']}

        auth = {'Authorization': f'Device {device.api_token}'}
        missing = client.post('/api/v1/device/update', headers=auth)
        assert missing.status_code == 400
        assert missing.json() == {field: ['This field is required.'] for field in DETAILS}
        updated = client.post('/api/v1/device/update', {**DETAILS, 'software_version': '5.0.0'}, headers=auth)
        assert updated.status_code == 200
        device.refresh_from_db()
        assert device.software_version == '5.0.0'

        rotated = client.post('/api/v1/device/roll', headers=auth)
        assert rotated.status_code == 200
        device.refresh_from_db()
        assert device.api_token and device.api_token != data['api_token']
        assert rotated.json()['api_token'] == device.api_token
        assert client.post('/api/v1/device/revoke', headers=auth).status_code == 401

        current = {'Authorization': f'Device {device.api_token}'}
        assert client.post('/api/v1/device/revoke', headers=current).status_code == 200
        device.refresh_from_db()
        assert device.revoked
        assert client.post('/api/v1/device/roll', headers=current).status_code == 401


def test_invalid_device_setup(client, db):
    missing = client.post('/api/v1/device/initialize')
    assert missing.status_code == 400
    assert missing.json() == {field: ['This field is required.'] for field in (*DETAILS, 'token')}
    unknown = client.post('/api/v1/device/initialize', {**DETAILS, 'token': 'unknown'})
    assert unknown.status_code == 400
    assert unknown.json() == {'token': ['Unknown initialization token.']}


@pytest.mark.parametrize('action', ['update', 'roll', 'revoke'])
def test_device_management_requires_device_credentials(client, team, action):
    token = team.tokens.create(name='Team')
    path = f'/api/v1/device/{action}'
    assert client.post(path, DETAILS).status_code == 401
    assert client.post(path, DETAILS, headers={'Authorization': f'Token {token.token}'}).status_code == 401
