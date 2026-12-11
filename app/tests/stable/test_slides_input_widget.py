from bs4 import BeautifulSoup

from eventyay.common.forms.widgets import SlidesWidget


def render_slides_widget():
    widget = SlidesWidget()
    widget.max_items = 3
    widget.max_size = 10 * 1024 * 1024
    html = widget.render('slides', None, attrs={'id': 'id_slides'})
    return BeautifulSoup(html, 'html.parser')


def test_slides_widget_has_a_single_file_picker():
    soup = render_slides_widget()

    labels = soup.find_all('label', attrs={'for': 'id_slides_files'})
    assert len(labels) == 1
    assert labels[0].get_text(strip=True) == 'Choose file'


def test_slides_widget_keeps_its_picker_inside_the_shared_wrapper():
    soup = render_slides_widget()

    wrapper = soup.select_one('.eventyay-file-pick-wrapper')
    assert wrapper is not None

    assert wrapper.find('label', attrs={'for': 'id_slides_files'}) is not None
    assert wrapper.find('input', attrs={'name': 'slides_files', 'id': 'id_slides_files'}) is not None
    assert wrapper.select_one('span.eventyay-file-name') is not None


def test_slides_widget_announces_the_picked_file_name():
    soup = render_slides_widget()

    span = soup.select_one('span.eventyay-file-name')
    assert span['aria-live'] == 'polite'
