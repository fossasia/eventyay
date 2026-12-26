from pathlib import Path


def test_series_products_uses_exists_for_quotas():
    src = Path('eventyay/presale/views/event.py').read_text(encoding='utf-8')
    assert "has_quota=Exists(Quota.objects.filter(products=OuterRef('pk')))" in src
    assert 'quotac=Count' not in src
