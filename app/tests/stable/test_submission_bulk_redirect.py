from types import SimpleNamespace
from unittest.mock import patch

import pytest
from django.contrib.messages.storage.cookie import CookieStorage

from eventyay.orga.views.submission_bulk import SubmissionBulkStart


@pytest.mark.parametrize('action', ['invalid', 'delete'])
@pytest.mark.parametrize('base', ['/orga/event/org/conf/submissions/', '//example.org/'])
def test_bulk_error_redirect_keeps_filters_on_local_lists_only(rf, action, base):
    request = rf.post('/?tag=a&tag=b&q=hello+world', {'action': action})
    request.event = SimpleNamespace(orga_urls=SimpleNamespace(submissions=base))
    request._messages = CookieStorage(request)

    with patch('eventyay.orga.views.submission_bulk.resolve_posted_codes', return_value=[]):
        response = SubmissionBulkStart().post(request)

    assert response.status_code == 302
    assert response.url == ('/' if base.startswith('//') else f'{base}?tag=a&tag=b&q=hello+world')
