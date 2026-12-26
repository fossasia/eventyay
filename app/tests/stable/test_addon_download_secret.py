from pathlib import Path


def test_addon_download_urls_do_not_expose_parent_web_secret():
    cart = Path('eventyay/presale/templates/pretixpresale/event/fragment_cart.html').read_text(encoding='utf-8')
    dl = Path('eventyay/presale/templates/pretixpresale/event/fragment_downloads.html').read_text(encoding='utf-8')
    assert 'line.addon_to.web_secret' not in cart
    assert 'tickets_with_download.0.addon_to.web_secret' not in dl
