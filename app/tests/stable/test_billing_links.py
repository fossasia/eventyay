from types import SimpleNamespace
from unittest.mock import patch

import pytest
from django.template import Context
from django.template.loader import get_template
from django.template.loader_tags import BlockNode
from django.urls import reverse

from eventyay.control.forms.organizer_forms.organizer_form import BillingSettingsForm


@pytest.mark.parametrize('complete', [True, False])
def test_billing_links_use_request_organizer(rf, complete):
    request = rf.get('/?next=/organizer/other/billing')
    request.organizer = SimpleNamespace(slug='conference', settings=SimpleNamespace(locales=['en'], locale='en'))
    with patch.object(BillingSettingsForm, 'set_initial_data'):
        form = BillingSettingsForm(organizer=request.organizer)
    template = get_template('pretixcontrol/organizers/billing.html').template
    inside = next(node for node in template.nodelist.get_nodes_by_type(BlockNode) if node.name == 'inside')
    context = Context({'request': request, 'form': form, 'is_general_information_fulfilled': complete})
    with context.bind_template(template):
        html = inside.render(context)

    kwargs = {'organizer': 'conference'}
    back = reverse('eventyay_common:organizer.billing', kwargs=kwargs)
    assert f'href="{back}"' in html
    for attr, route in [('setup', 'setup_intent'), ('save', 'save_payment_information')]:
        url = reverse(f'control:organizer.{route}', kwargs=kwargs)
        assert (f'data-{attr}-url="{url}"' in html) is complete
