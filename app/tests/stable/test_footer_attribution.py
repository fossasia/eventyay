import pytest
from django.test import override_settings


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
@pytest.mark.parametrize('page', ['startpage', 'login', 'system page', 'organizer', 'event'])
def test_powered_by_is_below_the_footer_menu(client, event, page):
    url = {
        'startpage': '/',
        'login': '/login/',
        'system page': '/terms/',
        'organizer': f'/{event.organizer.slug}/',
        'event': f'/{event.organizer.slug}/{event.slug}/',
    }[page]
    response = client.get(url)
    assert response.status_code == 200
    html = response.content.decode()
    footer = html[html.rindex('<footer') : html.rindex('</footer>')]
    assert footer.index('core-footer-nav') < footer.index('class="footer-attribution"') < footer.index('powered by')
