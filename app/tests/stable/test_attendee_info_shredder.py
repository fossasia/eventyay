import json

import pytest
from django_scopes import scope

from eventyay.base.shredder import AttendeeInfoShredder


@pytest.mark.django_db
def test_attendee_info_shredder_masks_every_row_in_order_modified_logs(event):
    with scope(organizer=event.organizer, event=event):
        log = event.log_action(
            'eventyay.event.order.modified',
            data={
                'data': [
                    {
                        'attendee_name': 'Hans',
                        'company': 'Acme',
                        'street': 'Main St 1',
                        'zipcode': '12345',
                        'city': 'Town',
                        'country': 'DE',
                        'state': 'BW',
                    },
                    {
                        'attendee_name': 'Anna',
                        'company': 'Beta',
                        'street': 'Side St 2',
                        'zipcode': '54321',
                        'city': 'Burg',
                        'country': 'AT',
                        'state': 'W',
                    },
                ],
            },
        )

        AttendeeInfoShredder(event).shred_data()

        log.refresh_from_db()
        rows = json.loads(log.data)['data']
        assert len(rows) == 2
        for row in rows:
            assert all(
                row[key] == '█' for key in ('attendee_name', 'company', 'street', 'zipcode', 'city', 'country', 'state')
            )
        assert log.shredded
