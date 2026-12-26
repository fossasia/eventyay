from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from rest_framework.exceptions import PermissionDenied

from eventyay.api.views.upload import UploadView


def test_upload_post_rejects_read_only_oauth_token():
    auth = MagicMock()
    auth.allow_scopes.return_value = False
    request = SimpleNamespace(auth=auth, data={})
    with pytest.raises(PermissionDenied):
        UploadView().post(request)
    auth.allow_scopes.assert_called_once_with(['write'])
