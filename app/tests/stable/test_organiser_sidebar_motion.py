"""Closed mobile drawers must keep their links out of the tab order."""

import re
from pathlib import Path

import pytest


STATIC = Path(__file__).resolve().parents[2] / 'eventyay' / 'static'


@pytest.mark.parametrize(
    ('stylesheet', 'breakpoint', 'selector'),
    [
        ('pretixcontrol/css/sidebar-hover.css', 767, 'body.sidebar-minimized .sidebar'),
        ('orga/css/_layout.css', 768, 'aside.sidebar'),
    ],
)
def test_closed_mobile_drawer_hides_links_even_with_reduced_motion(stylesheet, breakpoint, selector):
    css = (STATIC / stylesheet).read_text()
    media = f'@media (max-width: {breakpoint}px) {{'
    blocks = (section.split('\n}', 1)[0] for section in css.split(media)[1:])
    rules = [rule for block in blocks for rule in re.findall(re.escape(selector) + r'\s*\{([^}]*)\}', block)]
    assert any('visibility: hidden;' in rule for rule in rules)
