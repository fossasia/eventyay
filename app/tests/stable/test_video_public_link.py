import re
from pathlib import Path

import eventyay


EVENTYAY_ROOT = Path(eventyay.__file__).parent
VIDEO_WEBAPP_SRC = EVENTYAY_ROOT / 'webapp' / 'video' / 'src'
APPBAR_VUE = VIDEO_WEBAPP_SRC / 'components' / 'AppBar.vue'
VIDEO_MAIN_JS = VIDEO_WEBAPP_SRC / 'main.js'


def extract_pug_element_attrs(source: str, prefix: str) -> str:
    """Return the attribute block inside the first matching Pug element call."""
    start = source.find(prefix)
    assert start != -1, f'Could not find {prefix!r} in {APPBAR_VUE}'
    open_paren = start + len(prefix) - 1

    depth = 0
    for idx in range(open_paren, len(source)):
        char = source[idx]
        if char == '(':
            depth += 1
        elif char == ')':
            depth -= 1
            if depth == 0:
                return source[open_paren + 1 : idx]
    raise AssertionError(f'Unclosed parentheses for {prefix!r}')


def test_app_bar_view_public_video_opens_in_new_tab():
    """View Public Video link opens in a new tab with safe rel attributes and organizer auth hash."""
    source = APPBAR_VUE.read_text(encoding='utf-8')
    attrs = extract_pug_element_attrs(source, 'a.nav-view-event(')

    assert 'v-if="showPublicVideoLink"' in attrs
    assert ':href="publicVideoHref"' in attrs
    assert 'target="_blank"' in attrs
    rel_match = re.search(r'rel="([^"]+)"', attrs)
    assert rel_match is not None, 'Expected rel attribute alongside target="_blank"'
    rel_tokens = set(rel_match.group(1).split())
    assert {'noopener', 'noreferrer'} <= rel_tokens
    assert '@click="onViewPublicVideo"' in attrs
    assert '@click.prevent' not in attrs
    assert "params.set('auth_mode', 'organizer')" in source


def test_video_main_propagates_organizer_auth_mode_for_new_tab():
    """New public video tab preserves organizer auth mode from URL hash instead of stale JWT."""
    source = VIDEO_MAIN_JS.read_text(encoding='utf-8')

    assert "const authMode = hashParams.get('auth_mode')" in source
    assert 'init({ token, inviteToken, authMode })' in source
    assert "if (isOrganizerArea || authMode === 'organizer')" in source
