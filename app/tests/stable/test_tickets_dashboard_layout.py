import shutil
import subprocess
from pathlib import Path

import pytest


STATIC = Path(__file__).resolve().parents[2] / 'eventyay/static'


def run_browser_test(tmp_path, html, script):
    browser = shutil.which('google-chrome') or shutil.which('chromium') or shutil.which('chrome.exe')
    if browser is None:
        pytest.skip('Chrome or Chromium is required for dashboard layout tests')
    version = subprocess.run([browser, '--version'], check=False, capture_output=True, timeout=10)
    if version.returncode:
        pytest.skip('Chrome or Chromium is required for dashboard layout tests')
    page = tmp_path / 'index.html'
    page.write_text(html + '<script src="measure.js"></script>', encoding='utf-8')
    (tmp_path / 'measure.js').write_text(script, encoding='utf-8')
    result = subprocess.run(
        [
            browser,
            '--headless',
            '--disable-dev-shm-usage',
            '--allow-file-access-from-files',
            f'--user-data-dir={tmp_path / "chrome"}',
            '--dump-dom',
            page.as_uri(),
        ],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    assert '<body>PASS</body>' in result.stdout, result.stdout


def test_tickets_action_cards_wrap_and_row_headers_keep_case(tmp_path):
    css = STATIC / 'eventyay-common/css/common_dashboard.css'
    run_browser_test(
        tmp_path,
        f'<!doctype html><link rel="stylesheet" href="{css.as_uri()}"><body>'
        '<div class="td-dashboard tickets-dashboard" style="width: 660px;">'
        '<div class="td-action-grid">'
        + '<article class="td-action-card">Alert</article>'
        * 5
        + '</div><table class="td-activity-table"><thead><tr><th scope="col">Product</th></tr></thead>'
        '<tbody><tr><th scope="row">Mixed Case Product</th></tr></tbody></table></div>',
        """
        window.addEventListener('load', () => {
            const cards = [...document.querySelectorAll('.td-action-card')];
            const grid = document.querySelector('.td-action-grid').getBoundingClientRect();
            const row = getComputedStyle(document.querySelector('th[scope=row]'));
            const column = getComputedStyle(document.querySelector('th[scope=col]'));
            const wraps = cards[0].getBoundingClientRect().top < cards.at(-1).getBoundingClientRect().top;
            const fits = cards.every(card => {
                const bounds = card.getBoundingClientRect();
                return bounds.left >= grid.left - 1 && bounds.right <= grid.right + 1;
            });
            document.body.textContent = wraps && fits && row.textTransform === 'none'
                && row.fontSize === '13px' && column.textTransform === 'uppercase' ? 'PASS' : 'FAIL';
        });
        """,
    )


@pytest.mark.parametrize(
    'subevent,tickets,expected',
    [
        ('123', True, 'widgets.json?subevent=123&dashboard=tickets'),
        ('', True, 'widgets.json?dashboard=tickets'),
        ('123', False, 'widgets.json?subevent=123'),
        ('', False, 'widgets.json'),
    ],
)
def test_lazy_widgets_query_without_urlsearchparams_size(subevent, tickets, expected):
    node = shutil.which('node')
    if node is None:
        pytest.skip('Node.js is required for the widget URL compatibility test')
    script = """
        const fs = require('node:fs');
        const vm = require('node:vm');
        const [filename, subevent, tickets] = process.argv.slice(1);
        delete URLSearchParams.prototype.size;
        let url;
        const $ = arg => {
            if (typeof arg === 'function') arg();
            else return {length: 1};
        };
        $.getJSON = value => { url = value; };
        const document = {
            querySelector: selector => selector === '.tickets-dashboard'
                ? tickets === 'True' : {value: subevent},
        };
        vm.runInNewContext(fs.readFileSync(filename, 'utf-8'), {$, document, URLSearchParams});
        process.stdout.write(url);
    """
    result = subprocess.run(
        [node, '-e', script, str(STATIC / 'pretixcontrol/js/ui/dashboard.js'), subevent, str(tickets)],
        capture_output=True,
        text=True,
        check=True,
        timeout=10,
    )
    assert result.stdout == expected
