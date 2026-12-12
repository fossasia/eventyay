from pathlib import Path
import re


APP_ROOT = Path(__file__).resolve().parents[2]


def test_talks_sidebar_motion_has_desktop_and_mobile_rules():
    layout = (APP_ROOT / 'eventyay/static/orga/css/_layout.css').read_text(encoding='utf-8')

    assert '@media (min-width: 769px) and (prefers-reduced-motion: no-preference)' in layout
    assert '@media (min-width: 769px) and (hover: hover)' in layout
    assert 'transition: margin-left 0.2s cubic-bezier(0.4, 0, 0.2, 1), margin-right 0.2s cubic-bezier(0.4, 0, 0.2, 1);' in layout
    assert re.search(
        r'@media \(prefers-reduced-motion: no-preference\)\s*\{\s*transition: transform 0\.2s cubic-bezier\(0\.4, 0, 0\.2, 1\);',
        layout,
    )


def test_talks_mobile_drawer_moves_offscreen_in_both_directions():
    layout = (APP_ROOT / 'eventyay/static/orga/css/_layout.css').read_text(encoding='utf-8')

    assert re.search(r'html\.rtl aside\.sidebar\s*\{\s*transform: translateX\(100%\);', layout)
    assert re.search(r'html\.rtl aside\.sidebar-uncollapsed\s*\{\s*transform: translateX\(-100%\);', layout)


def test_closed_talks_mobile_drawer_is_inert():
    sidebar_script = (APP_ROOT / 'eventyay/static/orga/js/sidebar.js').read_text(encoding='utf-8')

    assert 'sidebar.inert = isMobile() && !sidebar.classList.contains(cls)' in sidebar_script
    assert 'syncSidebarInteractivity()' in sidebar_script


def test_tickets_sidebar_motion_covers_reduced_motion_and_rtl():
    sidebar_styles = (APP_ROOT / 'eventyay/static/pretixcontrol/scss/_sidebar.scss').read_text(encoding='utf-8')
    hover_styles = (APP_ROOT / 'eventyay/static/pretixcontrol/css/sidebar-hover.css').read_text(encoding='utf-8')

    assert '@media (min-width: 768px) and (prefers-reduced-motion: no-preference)' in sidebar_styles
    assert 'transition: margin-left 0.2s cubic-bezier(0.4, 0, 0.2, 1), margin-right 0.2s cubic-bezier(0.4, 0, 0.2, 1);' in sidebar_styles
    assert '@media (min-width: 769px) and (hover: hover)' in hover_styles
