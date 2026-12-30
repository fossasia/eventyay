import pytest
from django.test import RequestFactory, override_settings

from eventyay.base.views.metrics import serve_metrics


@pytest.mark.parametrize(
    'authorization',
    [
        'Basic',
        'Basic !!!invalid!!!',
        'Basic /w==',
        'Basic Zm9v',
    ],
)
@override_settings(METRICS_ENABLED=True)
def test_metrics_view_rejects_malformed_authorization(authorization):
    request = RequestFactory().get('/metrics/', HTTP_AUTHORIZATION=authorization)
    response = serve_metrics(request)

    assert response.status_code == 401
    assert response['WWW-Authenticate'] == 'Basic realm="metrics"'
