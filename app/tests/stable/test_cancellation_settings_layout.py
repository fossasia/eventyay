from datetime import time

from bs4 import BeautifulSoup
from django.urls import reverse

from eventyay.base.reldate import RelativeDateWrapper
from tests.tickets.base import extract_form_fields


def test_cancellation_settings_renders_all_tabs_and_saves_deadlines(organizer_client, event, settings):
    settings.SITE_URL = 'https://testserver'
    url = reverse('control:event.settings.cancel', kwargs={'organizer': event.organizer.slug, 'event': event.slug})
    response = organizer_client.get(url)
    assert response.status_code == 200

    doc = BeautifulSoup(response.content, 'html.parser')
    form = doc.select_one('form.cancellation-settings')
    tabs = form.select('.tabbed-form > fieldset')
    assert len(tabs) == 3
    assert form.select_one('.cancellation-settings-actions button[type=submit]') is not None

    data = extract_form_fields(form)
    deadline_fields = ('cancel_allow_user_until', 'cancel_allow_user_paid_until', 'change_allow_user_until')
    for index, (tab, field) in enumerate(zip(tabs, deadline_fields, strict=True), start=1):
        name = response.context['form'][field].html_name
        radio = tab.select_one(f'input[name="{name}_0"][value=relative]')
        assert radio is not None
        relative_row = radio.find_parent(class_='radio')
        assert relative_row.select_one(f'input[name="{name}_2"]') is not None
        assert relative_row.select_one(f'select[name="{name}_3"]') is not None
        assert relative_row.select_one(f'input[name="{name}_4"]') is not None

        data.update(
            {
                f'{name}_0': 'relative',
                f'{name}_2': str(index),
                f'{name}_3': 'date_from',
                f'{name}_4': '12:30',
            }
        )

    saved = organizer_client.post(url, data)
    assert saved.status_code == 302

    event.settings.flush()
    for index, field in enumerate(deadline_fields, start=1):
        deadline = event.settings.get(field, as_type=RelativeDateWrapper).data
        assert deadline.days_before == index
        assert deadline.base_date_name == 'date_from'
        assert deadline.time == time(12, 30)
