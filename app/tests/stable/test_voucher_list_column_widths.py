import json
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


def _find_browser() -> str | None:
    return (
        shutil.which('google-chrome')
        or shutil.which('chromium')
        or shutil.which('chrome.exe')
        or next(
            (
                candidate
                for candidate in (
                    '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
                    '/Applications/Chromium.app/Contents/MacOS/Chromium',
                )
                if Path(candidate).is_file()
            ),
            None,
        )
    )


def test_voucher_list_declares_fixed_desktop_column_widths():
    """Desktop voucher table keeps stable column widths when voucher groups expand."""
    template_html = VOUCHERS_TEMPLATE.read_text(encoding='utf-8')
    css_text = TICKETS_MOBILE_CSS.read_text(encoding='utf-8')

    assert 'vouchers-table-subevents' in template_html

    desktop_block = re.search(r'@media\s*\(min-width:\s*768px\)\s*\{(.*)$', css_text, flags=re.S)
    assert desktop_block is not None
    desktop_css = desktop_block.group(1)

    assert 'table-layout: fixed;' in desktop_css
    assert 'overflow-wrap: anywhere;' in desktop_css
    for column_class in DESKTOP_COLUMN_CLASSES:
        assert column_class in template_html
        assert f'.{column_class}' in desktop_css


@pytest.mark.parametrize('has_subevents', [False, True])
def test_voucher_group_expansion_preserves_header_column_geometry(tmp_path, has_subevents):
    """Expanding or collapsing a voucher group in Chrome must not shift or resize any column."""
    browser = _find_browser()
    if browser is None:
        pytest.skip('Chrome or Chromium is required for the voucher table layout test')

    table_class = 'table table-hover table-flip tickets-table vouchers-table'
    if has_subevents:
        table_class += ' vouchers-table-subevents'

    colspan = 8 if has_subevents else 7
    date_header = (
        '<th class="vouchers-col-date">Date <a href="#">v</a> <a href="#">^</a></th>'
        if has_subevents
        else ''
    )
    empty_date_cell = '<td></td>' if has_subevents else ''
    member_date_cell = '<td>Main Conference Day 1 – Dec 26, 2026</td>' if has_subevents else ''

    page = tmp_path / 'vouchers.html'
    page.write_text(
        f"""<!doctype html>
        <meta charset="utf-8">
        <meta name="viewport" content="width=device-width, initial-scale=1">
        <style>
          * {{ box-sizing: border-box; }}
          body {{ margin: 0; font-size: 14px; }}
          #page-wrapper {{ width: 970px; padding: 0; }}
          .hidden {{ display: none !important; }}
          .table-responsive {{ overflow-x: auto; }}
          .table {{ width: 100%; border-collapse: collapse; }}
          .table th, .table td {{ padding: 8px; border-top: 1px solid #ddd; text-align: left; }}
          .btn {{ display: inline-block; padding: 5px 10px; font-size: 12px; }}
        </style>
        <link rel="stylesheet" href="{TICKETS_MOBILE_CSS.as_uri()}">
        <div id="page-wrapper">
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
                  <td class="list-name-cell"><strong>SPEAKER-DEMO-7251-LONG-UNBROKEN-VOUCHER-CODE</strong></td>
                  <td class="list-meta">
                    <span class="category-pill">0 / 1</span>
                    <small class="text-muted">$0.00 / $50.00</small>
                  </td>
                  <td>Dec 31, 2026</td>
                  <td class="list-meta"><span class="category-pill">speaker-demo-7251-long-tag</span></td>
                  <td>
                    Any product in quota "Very Long Quota Name For Speakers"
                    <small class="text-muted">Row A Seat 12</small>
                  </td>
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
        """,
        encoding='utf-8',
    )

    harness = tmp_path / 'index.html'
    harness.write_text(
        '<!doctype html><iframe src="vouchers.html" width="1280" height="900"></iframe>'
        '<script src="measure.js"></script>',
        encoding='utf-8',
    )
    (tmp_path / 'measure.js').write_text(
        """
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
            const horizontalOverflow = wrapper.scrollWidth > wrapper.clientWidth + 1;
            rows.forEach((row) => row.classList.add('hidden'));
            const collapsed = snapshot();
            const maxDelta = Math.max(maxDiff(before, expanded), maxDiff(before, collapsed));
            document.body.textContent = JSON.stringify({
                maxDelta,
                overflowingCells,
                horizontalOverflow,
            });
        });
        """,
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
    payload = json.loads(match.group(1))
    assert payload == {'maxDelta': 0, 'overflowingCells': 0, 'horizontalOverflow': False}, payload


def test_voucher_list_mobile_cards_do_not_overflow(tmp_path):
    """Desktop fixed-width rules must not break the mobile card layout below 768px."""
    browser = _find_browser()
    if browser is None:
        pytest.skip('Chrome or Chromium is required for the voucher mobile layout test')

    page = tmp_path / 'vouchers_mobile.html'
    page.write_text(
        f"""<!doctype html>
        <meta charset="utf-8">
        <meta name="viewport" content="width=device-width, initial-scale=1">
        <style>
          * {{ box-sizing: border-box; }}
          body {{ margin: 0; font-size: 14px; }}
          #page-wrapper {{ padding: 0 15px; }}
          .hidden {{ display: none !important; }}
          .table {{ width: 100%; border-collapse: collapse; }}
          .table th, .table td {{ padding: 8px; }}
        </style>
        <link rel="stylesheet" href="{TICKETS_MOBILE_CSS.as_uri()}">
        <div id="page-wrapper">
          <div class="table-responsive">
            <table class="table table-hover table-flip tickets-table vouchers-table">
              <thead>
                <tr>
                  <th class="vouchers-col-select"><input type="checkbox" /></th>
                  <th class="vouchers-col-code">Voucher code</th>
                  <th class="vouchers-col-redemptions">Redemptions</th>
                  <th class="vouchers-col-expiry">Expiry</th>
                  <th class="vouchers-col-tag">Tag</th>
                  <th class="vouchers-col-product">Product</th>
                  <th class="vouchers-col-actions"></th>
                </tr>
              </thead>
              <tbody>
                <tr class="voucher-group-member voucher-group-member-row" data-voucher-group-member="1">
                  <td class="list-select"><input type="checkbox" /></td>
                  <td class="list-name-cell"><strong>SPEAKER-DEMO-7251-A1B2C3</strong></td>
                  <td class="list-meta"><span class="category-pill">0 / 1</span></td>
                  <td>Dec 31, 2026</td>
                  <td class="list-meta"><span class="category-pill">speaker-demo-7251</span></td>
                  <td>Speaker Pass</td>
                  <td class="list-actions text-right flip"><a href="#">d</a></td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>
        """,
        encoding='utf-8',
    )

    harness = tmp_path / 'index.html'
    harness.write_text(
        '<!doctype html><iframe src="vouchers_mobile.html" width="375" height="812"></iframe>'
        '<script src="measure.js"></script>',
        encoding='utf-8',
    )
    (tmp_path / 'measure.js').write_text(
        """
        window.addEventListener('load', () => {
            const doc = document.querySelector('iframe').contentDocument;
            const table = doc.querySelector('.vouchers-table');
            const display = getComputedStyle(table).display;
            const overflow = doc.documentElement.scrollWidth > doc.documentElement.clientWidth + 1;
            document.body.textContent = JSON.stringify({ display, overflow });
        });
        """,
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
    payload = json.loads(match.group(1))
    assert payload == {'display': 'block', 'overflow': False}, payload
