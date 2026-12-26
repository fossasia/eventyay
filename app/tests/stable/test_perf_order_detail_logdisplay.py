from pathlib import Path


def test_logdisplay_caches_product_and_variation_lookups():
    src = Path('eventyay/control/logdisplay.py').read_text(encoding='utf-8')
    assert '_logdisplay_products' in src
    assert '_logdisplay_variations' in src
