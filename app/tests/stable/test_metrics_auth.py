import base64

import pytest
from django.test import override_settings


@pytest.mark.django_db
@override_settings(HAS_REDIS=True, METRICS_ENABLED=True, METRICS_USER='foo', METRICS_PASSPHRASE='bar')
@pytest.mark.parametrize(
    'auth_header',
    [
        'Basic',
        'Basic !!!invalid!!!',
        'Basic /w==',
        f'Basic {base64.b64encode(b"foo").decode("ascii")}',
        f'Basic {base64.b64encode("café:bar".encode("utf-8")).decode("ascii")}',
    ],
)
def test_metrics_view_malformed_auth_header(client, auth_header):
    response = client.get('/metrics/', HTTP_AUTHORIZATION=auth_header)
    assert response.status_code == 401
    assert response['WWW-Authenticate'] == 'Basic realm="metrics"'
