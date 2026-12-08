from types import SimpleNamespace

import pytest
from django.http import HttpResponse
from django.test import RequestFactory
from django.urls import reverse

from eventyay.control import middleware as control_middleware


@pytest.mark.parametrize(
    'route, kwargs',
    [
        ('eventyay_common:account.2fa', {}),
        ('eventyay_common:account.2fa.add-device', {}),
        ('eventyay_common:account.2fa.enable', {}),
        ('eventyay_common:account.2fa.disable', {}),
        ('eventyay_common:account.2fa.regenemergency', {}),
        ('eventyay_common:account.2fa.confirm.totp', {'device_id': '1'}),
        ('eventyay_common:account.2fa.confirm.webauthn', {'device_id': '1'}),
        ('eventyay_common:account.2fa.delete', {'devicetype': 'totp', 'device_id': '1'}),
        ('eventyay_common:auth.logout', {}),
        ('control:user.reauth', {}),
    ],
)
def test_obligatory_2fa_allows_setup_routes(route, kwargs, settings, monkeypatch):
    settings.EVENTYAY_OBLIGATORY_2FA = True
    monkeypatch.setattr(control_middleware, 'assert_session_valid', lambda request: None)

    request = RequestFactory().get(reverse(route, kwargs=kwargs))
    request.user = SimpleNamespace(is_authenticated=True, require_2fa=False)

    response = control_middleware.PermissionMiddleware(lambda request: HttpResponse('ok'))(request)

    assert response.status_code == 200


def test_obligatory_2fa_still_redirects_protected_pages(settings, monkeypatch):
    settings.EVENTYAY_OBLIGATORY_2FA = True
    monkeypatch.setattr(control_middleware, 'assert_session_valid', lambda request: None)

    request = RequestFactory().get(reverse('eventyay_common:account.general'))
    request.user = SimpleNamespace(is_authenticated=True, require_2fa=False)

    response = control_middleware.PermissionMiddleware(lambda request: HttpResponse('ok'))(request)

    assert response.status_code == 302
    assert response['Location'] == reverse('eventyay_common:account.2fa')
