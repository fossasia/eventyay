from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from rest_framework.exceptions import PermissionDenied

from eventyay.api.views.upload import UploadView
from eventyay.base.models.organizer import TeamAPIToken


def test_event_limited_token_blocks_can_change_teams_but_keeps_non_admin_org_perms():
    org = SimpleNamespace(pk=1)
    team = SimpleNamespace(
        organizer=org,
        all_events=False,
        permission_set=lambda: {'can_change_teams', 'can_view_orders'},
        has_permission=lambda p: p in {'can_change_teams', 'can_view_orders'},
    )
    tok = SimpleNamespace(team=team)
    assert TeamAPIToken.get_organizer_permission_set(tok, org) == {'can_view_orders'}
    assert TeamAPIToken.has_organizer_permission(tok, org, 'can_change_teams') is False
    assert TeamAPIToken.has_organizer_permission(tok, org, 'can_view_orders') is True
    assert TeamAPIToken.has_organizer_permission(tok, org, None) is True


def test_upload_post_rejects_read_only_oauth_token():
    auth = MagicMock()
    auth.allow_scopes.return_value = False
    with pytest.raises(PermissionDenied):
        UploadView().post(SimpleNamespace(auth=auth, data={}))
    auth.allow_scopes.assert_called_once_with(['write'])
