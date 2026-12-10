import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest


APP_DIR = Path(__file__).resolve().parents[2]
VOUCHERS_TEMPLATE = APP_DIR / 'eventyay/control/templates/pretixcontrol/vouchers/index.html'
TICKETS_MOBILE_CSS = APP_DIR / 'eventyay/static/pretixcontrol/css/tickets-mobile.css'
DESKTOP_COLUMN_CLASSES = (
    'vouchers-col-select',
    'vouchers-col-code',
    'vouchers-col-redemptions',
    'vouchers-col-expiry',
    'vouchers-col-tag',
    'vouchers-col-product',
    'vouchers-col-date',
    'vouchers-col-actions',
)
WINDOWS_CHROME_REL_PATH = Path('Google') / 'Chrome' / 'Application' / 'chrome.exe'
DEFAULT_BROWSER_PATHS = (
    '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
    '/Applications/Chromium.app/Contents/MacOS/Chromium',
    r'C:\Program Files\Google\Chrome\Application\chrome.exe',
    r'C:\Program Files (x86)\Google\Chrome\Application\chrome.exe',
)
WINDOWS_PROGRAM_DIRS = (
    'PROGRAMFILES',
    'ProgramFiles',
    'PROGRAMFILES(X86)',
    'ProgramFiles(x86)',
    'LOCALAPPDATA',
    'LocalAppData',
)


def _candidate_browser_paths() -> list[str]:
    """Return platform-standard Chrome and Chromium executable paths."""
    candidates: list[str] = list(DEFAULT_BROWSER_PATHS[:2])
    for env_var in WINDOWS_PROGRAM_DIRS:
        base = os.environ.get(env_var, '').strip()
        if base:
            candidate = str(Path(base) / WINDOWS_CHROME_REL_PATH)
            if candidate not in candidates:
                candidates.append(candidate)
    for default_path in DEFAULT_BROWSER_PATHS[2:]:
        if default_path not in candidates:
            candidates.append(default_path)
    return candidates


def _find_browser() -> str | None:
    """Locate Chrome or Chromium via CHROME_BIN, PATH, or standard install paths."""
    chrome_bin = os.environ.get('CHROME_BIN', '').strip()
    if chrome_bin:
        if Path(chrome_bin).is_file():
            return chrome_bin
        return shutil.which(chrome_bin)

    for binary in ('google-chrome', 'chromium', 'chromium-browser', 'chrome', 'chrome.exe'):
        resolved = shutil.which(binary)
        if resolved:
            return resolved

    return next((candidate for candidate in _candidate_browser_paths() if Path(candidate).is_file()), None)


def _run_chrome_measure(
    tmp_path: Path,
    *,
    page_html: str,
    measure_js: str,
    width: int,
    height: int,
) -> dict[str, bool | int | float | str]:
    """Render an HTML fixture inside a sized iframe in headless Chrome and return JSON metrics."""
    browser = _find_browser()
    if browser is None:
        pytest.skip('Chrome or Chromium is required for the voucher table layout test')

    (tmp_path / 'page.html').write_text(page_html, encoding='utf-8')
    (tmp_path / 'measure.js').write_text(measure_js, encoding='utf-8')
    harness = tmp_path / 'index.html'
    harness.write_text(
        f'<!doctype html><iframe src="page.html" width="{width}" height="{height}"></iframe>'
        '<script src="measure.js"></script>',
        encoding='utf-8',
    )

    result = subprocess.run(
        [
            browser,
            '--headless',
            '--disable-dev-shm-usage',
            '--allow-file-access-from-files',
            f'--user-data-dir={tmp_path / "chrome"}',
            '--dump-dom',
            harness.as_uri(),
        ],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    match = re.search(r'<body>(\{.*?\})</body>', result.stdout, flags=re.S)
    assert match is not None, result.stdout
    return json.loads(match.group(1))


def _build_voucher_page(*, has_subevents: bool) -> str:
    table_class = 'table table-hover table-flip tickets-table vouchers-table'
    if has_subevents:
        table_class += ' vouchers-table-subevents'

    colspan = 8 if has_subevents else 7
    date_header = '<th class="vouchers-col-date">Date <a href="#">v</a> <a href="#">^</a></th>' if has_subevents else ''
    empty_date_cell = '<td></td>' if has_subevents else ''
    member_date_cell = '<td>Main Conference Day 1 – Dec 26, 2026</td>' if has_subevents else ''

    return f"""<!doctype html>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <style>
      * {{ box-sizing: border-box; }}
      body {{
        margin: 0;
        font-family: "Helvetica Neue", Helvetica, Arial, sans-serif;
        font-size: 14px;
        line-height: 1.42857143;
      }}
      #wrapper {{ width: 100%; }}
      #page-wrapper {{ padding: 0 15px; }}
      .container-fluid {{ padding-left: 15px; padding-right: 15px; margin-left: auto; margin-right: auto; }}
      @media (min-width: 768px) {{
        #page-wrapper {{
          margin-left: 250px;
          padding: 0 30px;
          border-left: 1px solid #e7e7e7;
        }}
        body.sidebar-minimized #page-wrapper {{ margin-left: 45px; }}
      }}
      @media (max-width: 991px) {{
        #page-wrapper {{ padding: 0 10px; }}
        #page-wrapper > .container-fluid {{ padding-left: 4px; padding-right: 4px; }}
      }}
      @media (max-width: 767px) {{
        #page-wrapper {{ margin-left: 0 !important; }}
      }}
      .hidden {{ display: none !important; }}
      .table {{ width: 100%; border-collapse: collapse; }}
      .table th, .table td {{ padding: 8px; border-top: 1px solid #ddd; text-align: left; vertical-align: top; }}
      .btn {{ display: inline-block; padding: 5px 10px; font-size: 12px; border: 1px solid #ccc; }}
      .category-pill {{
        display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 12.25px; font-weight: 600;
      }}
    </style>
    <link rel="stylesheet" href="{TICKETS_MOBILE_CSS.as_uri()}">
    <body class="nojs sidebar-minimized">
      <div id="wrapper">
        <div id="page-wrapper">
          <div class="container-fluid">
            <div class="table-responsive">
              <table class="{table_class}">
                <thead>
                  <tr>
                    <th class="vouchers-col-select"><input type="checkbox" /></th>
                    <th class="vouchers-col-code">Voucher code <a href="#">v</a> <a href="#">^</a></th>
                    <th class="vouchers-col-redemptions">Redemptions <a href="#">v</a> <a href="#">^</a></th>
                    <th class="vouchers-col-expiry">Expiry <a href="#">v</a> <a href="#">^</a></th>
                    <th class="vouchers-col-tag">Tag <a href="#">v</a> <a href="#">^</a></th>
                    <th class="vouchers-col-product">Product <a href="#">v</a> <a href="#">^</a></th>
                    {date_header}
                    <th class="vouchers-col-actions"></th>
                  </tr>
                </thead>
                <tbody>
                  <tr data-voucher-group="1">
                    <td class="list-select"><input type="checkbox" /></td>
                    <td class="list-name-cell"><strong>speaker-demo-7251</strong></td>
                    <td class="list-meta"><span class="category-pill">1 / 6</span></td>
                    <td></td>
                    <td></td>
                    <td></td>
                    {empty_date_cell}
                    <td class="list-actions text-right flip">
                      <a class="btn btn-sm" href="#">e</a>
                      <a class="btn btn-sm" href="#">d</a>
                    </td>
                  </tr>
                  <tr class="voucher-group-member voucher-group-member-row hidden" data-voucher-group-member="1">
                    <td class="list-select"><input type="checkbox" /></td>
                    <td class="list-name-cell">
                      <strong><a class="prefixed-code" href="#">speakers-2026KCPU5KHVLNQXB4QH</a></strong>
                    </td>
                    <td class="list-meta">
                      <span class="category-pill">0 / 1</span>
                      <small class="text-muted">$0.00 / $50.00</small>
                    </td>
                    <td>Dec 31, 2026</td>
                    <td class="list-meta"><span class="category-pill">speaker-demo-7251</span></td>
                    <td>
                      Any product in quota "Speakers"
                      <small class="text-muted">Row A Seat 12</small>
                    </td>
                    {member_date_cell}
                    <td class="list-actions text-right flip">
                      <a class="btn btn-sm" href="#">c</a>
                      <a class="btn btn-sm" href="#">d</a>
                    </td>
                  </tr>
                  <tr class="voucher-group-member voucher-group-member-row hidden" data-voucher-group-member="1">
                    <td class="list-select"><input type="checkbox" /></td>
                    <td class="list-name-cell"><strong>SPEAKER-DEMO-7251-LONG-UNBROKEN-VOUCHER-CODE</strong></td>
                    <td class="list-meta"><span class="category-pill">0 / 1</span></td>
                    <td>Dec 31, 2026</td>
                    <td class="list-meta"><span class="category-pill">speaker-demo-7251-long-tag</span></td>
                    <td>Any product in quota "Very Long Quota Name For Speakers"</td>
                    {member_date_cell}
                    <td class="list-actions text-right flip">
                      <a class="btn btn-sm" href="#">c</a>
                      <a class="btn btn-sm" href="#">d</a>
                    </td>
                  </tr>
                  <tr class="voucher-group-load-more hidden" data-voucher-group-load-more="1">
                    <td colspan="{colspan}" class="text-center">
                      <button type="button" class="btn btn-sm">Load more vouchers</button>
                    </td>
                  </tr>
                </tbody>
              </table>
            </div>
          </div>
        </div>
      </div>
    </body>
    """


def test_find_browser_honors_chrome_bin_override(monkeypatch, tmp_path):
    """CHROME_BIN overrides PATH and standard paths when pointing to a valid executable or command."""
    custom_chrome = tmp_path / 'custom-chrome'
    custom_chrome.write_text('', encoding='utf-8')
    monkeypatch.setattr(
        shutil,
        'which',
        {'custom-chrome': '/usr/bin/custom-chrome', 'google-chrome': '/usr/bin/google-chrome'}.get,
    )

    monkeypatch.setenv('CHROME_BIN', str(custom_chrome))
    assert _find_browser() == str(custom_chrome)

    monkeypatch.setenv('CHROME_BIN', 'custom-chrome')
    assert _find_browser() == '/usr/bin/custom-chrome'

    monkeypatch.setenv('CHROME_BIN', str(tmp_path / 'missing-chrome'))
    assert _find_browser() is None


@pytest.mark.parametrize('env_var', ['PROGRAMFILES', 'PROGRAMFILES(X86)', 'LOCALAPPDATA'])
def test_find_browser_discovers_windows_env_install_paths(monkeypatch, tmp_path, env_var):
    """Windows Chrome installs under Program Files, Program Files (x86), or LocalAppData are discovered."""
    monkeypatch.delenv('CHROME_BIN', raising=False)
    for var in WINDOWS_PROGRAM_DIRS:
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(shutil, 'which', lambda _name: None)

    chrome_exe = tmp_path / WINDOWS_CHROME_REL_PATH
    chrome_exe.parent.mkdir(parents=True, exist_ok=True)
    chrome_exe.write_text('', encoding='utf-8')
    monkeypatch.setenv(env_var, str(tmp_path))
    monkeypatch.setattr(Path, 'is_file', lambda self: self == chrome_exe)

    assert _find_browser() == str(chrome_exe)


@pytest.mark.parametrize(
    'expected_path',
    [
        r'C:\Program Files\Google\Chrome\Application\chrome.exe',
        r'C:\Program Files (x86)\Google\Chrome\Application\chrome.exe',
    ],
)
def test_find_browser_includes_default_windows_install_paths(monkeypatch, expected_path):
    """Standard Windows Program Files install paths are checked even without env overrides."""
    monkeypatch.delenv('CHROME_BIN', raising=False)
    for var in WINDOWS_PROGRAM_DIRS:
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(shutil, 'which', lambda _name: None)
    monkeypatch.setattr(Path, 'is_file', lambda self, target=expected_path: str(self) == target)

    assert _find_browser() == expected_path


def test_voucher_list_declares_fixed_desktop_column_widths():
    """Desktop voucher table keeps stable column widths when voucher groups expand."""
    template_html = VOUCHERS_TEMPLATE.read_text(encoding='utf-8')
    css_text = TICKETS_MOBILE_CSS.read_text(encoding='utf-8')

    assert 'vouchers-table-subevents' in template_html

    desktop_block = re.search(r'@media\s*\(min-width:\s*768px\)\s*\{(.*)$', css_text, flags=re.S)
    assert desktop_block is not None
    desktop_css = desktop_block.group(1)

    assert '#page-wrapper .table-responsive:has(.vouchers-table)' in desktop_css
    assert 'overflow-x: auto;' in desktop_css
    assert 'table-layout: fixed;' in desktop_css
    assert 'overflow-wrap: anywhere;' in desktop_css
    for column_class in DESKTOP_COLUMN_CLASSES:
        assert column_class in template_html
        assert f'.{column_class}' in desktop_css


@pytest.mark.parametrize(
    ('viewport_width', 'expected_wrapper_width'),
    [
        (1280, 1144),
        (1024, 888),
    ],
)
@pytest.mark.parametrize('has_subevents', [False, True])
def test_voucher_group_expansion_preserves_header_column_geometry(
    tmp_path,
    viewport_width,
    expected_wrapper_width,
    has_subevents,
):
    """Desktop layouts at 1280px and 1024px fit inside the real control wrapper without shifting or clipping."""
    page_html = _build_voucher_page(has_subevents=has_subevents)
    measure_js = """
    window.addEventListener('load', () => {
        const doc = document.querySelector('iframe').contentDocument;
        const snapshot = () => [...doc.querySelectorAll('.vouchers-table thead th')].map((th) => {
            const rect = th.getBoundingClientRect();
            return { x: Math.round(rect.x * 10) / 10, width: Math.round(rect.width * 10) / 10 };
        });
        const maxDiff = (a, b) => Math.max(
            ...a.map((col, idx) => Math.max(
                Math.abs(b[idx].x - col.x),
                Math.abs(b[idx].width - col.width),
            ))
        );
        const rows = [
            ...doc.querySelectorAll('[data-voucher-group-member="1"], [data-voucher-group-load-more="1"]'),
        ];
        const before = snapshot();
        rows.forEach((row) => row.classList.remove('hidden'));
        const expanded = snapshot();
        const overflowingCells = [...doc.querySelectorAll('.vouchers-table tbody tr:not(.hidden) td')]
            .filter((td) => td.scrollWidth > td.clientWidth + 1).length;
        const wrapper = doc.querySelector('.table-responsive');
        const wrapperRect = wrapper.getBoundingClientRect();
        const actionButtons = [...doc.querySelectorAll('.vouchers-table tbody tr:not(.hidden) .list-actions .btn')];
        const clippedActionButtons = actionButtons
            .filter((btn) => {
                const rect = btn.getBoundingClientRect();
                return rect.left < wrapperRect.left - 1 || rect.right > wrapperRect.right + 1;
            }).length;
        const horizontalOverflow = wrapper.scrollWidth > wrapper.clientWidth + 1;
        const pageOverflows = doc.documentElement.scrollWidth > doc.documentElement.clientWidth + 1;
        const prefixedCodeLines = doc.querySelector('.prefixed-code').getClientRects().length;
        rows.forEach((row) => row.classList.add('hidden'));
        const collapsed = snapshot();
        const maxDelta = Math.max(maxDiff(before, expanded), maxDiff(before, collapsed));
        document.body.textContent = JSON.stringify({
            maxDelta,
            overflowingCells,
            clippedActionButtons,
            horizontalOverflow,
            pageOverflows,
            wrapperClientWidth: wrapper.clientWidth,
            prefixedCodeLines,
        });
    });
    """
    payload = _run_chrome_measure(
        tmp_path,
        page_html=page_html,
        measure_js=measure_js,
        width=viewport_width,
        height=900,
    )
    assert payload['maxDelta'] == 0, payload
    assert payload['overflowingCells'] == 0, payload
    assert payload['clippedActionButtons'] == 0, payload
    assert payload['horizontalOverflow'] is False, payload
    assert payload['pageOverflows'] is False, payload
    assert payload['wrapperClientWidth'] == expected_wrapper_width, payload
    if viewport_width == 1280:
        assert payload['prefixedCodeLines'] == 1, payload


@pytest.mark.parametrize('viewport_width', [800, 768])
@pytest.mark.parametrize('has_subevents', [False, True])
def test_voucher_list_narrow_desktop_scrolls_inside_table_responsive(tmp_path, viewport_width, has_subevents):
    """At narrow desktop widths below min-width, .table-responsive scrolls without overflowing the page."""
    page_html = _build_voucher_page(has_subevents=has_subevents)
    measure_js = """
    window.addEventListener('load', () => {
        const doc = document.querySelector('iframe').contentDocument;
        const wrapper = doc.querySelector('.table-responsive');
        const overflowX = getComputedStyle(wrapper).overflowX;
        const wrapperScrolls = wrapper.scrollWidth > wrapper.clientWidth;
        const pageOverflows = doc.documentElement.scrollWidth > doc.documentElement.clientWidth + 1;
        document.body.textContent = JSON.stringify({
            overflowX,
            wrapperScrolls,
            pageOverflows,
        });
    });
    """
    payload = _run_chrome_measure(
        tmp_path,
        page_html=page_html,
        measure_js=measure_js,
        width=viewport_width,
        height=1024,
    )
    assert payload == {'overflowX': 'auto', 'wrapperScrolls': True, 'pageOverflows': False}, payload


def test_voucher_list_mobile_cards_do_not_overflow(tmp_path):
    """Desktop fixed-width rules must not break the mobile card layout below 768px."""
    page_html = _build_voucher_page(has_subevents=False).replace(
        'class="voucher-group-member voucher-group-member-row hidden"',
        'class="voucher-group-member voucher-group-member-row"',
    )
    measure_js = """
    window.addEventListener('load', () => {
        const doc = document.querySelector('iframe').contentDocument;
        const table = doc.querySelector('.vouchers-table');
        const display = getComputedStyle(table).display;
        const overflow = doc.documentElement.scrollWidth > doc.documentElement.clientWidth + 1;
        document.body.textContent = JSON.stringify({ display, overflow });
    });
    """
    payload = _run_chrome_measure(
        tmp_path,
        page_html=page_html,
        measure_js=measure_js,
        width=375,
        height=812,
    )
    assert payload == {'display': 'block', 'overflow': False}, payload
