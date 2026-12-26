from unittest.mock import MagicMock, patch

from django.test import RequestFactory

from eventyay.control.views.orders import EventCancel


def test_event_cancel_first_post_renders_confirmation_without_dispatching():
    rf = RequestFactory()
    request = rf.post('/cancel/', data={'send': 'on'})
    view = EventCancel()
    view.request = request
    form = MagicMock()

    with (
        patch.object(view, 'do') as mock_do,
        patch.object(view, 'get_context_data', return_value={'form': form, 'needs_confirmation': True}) as mock_ctx,
        patch.object(view, 'render_to_response', return_value='confirm-page') as mock_render,
    ):
        resp = view.form_valid(form)

    assert resp == 'confirm-page'
    mock_do.assert_not_called()
    mock_ctx.assert_called_once_with(form=form, needs_confirmation=True)
    mock_render.assert_called_once()
