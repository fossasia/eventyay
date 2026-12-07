import shutil
import subprocess
from pathlib import Path

import pytest

@pytest.mark.parametrize(
    'width, stacked',
    [
        (320, True),
        (375, True),
        (768, True),
        (991, True),
        (992, False),
        (1440, False),
    ],
)
def test_speaker_voucher_responsive_layout(tmp_path, width, stacked):
    browser = (
        shutil.which('google-chrome')
        or shutil.which('chromium')
        or shutil.which('chrome.exe')
    )

    if browser is None:
        pytest.skip('Chrome or Chromium is required for layout testing')

    stylesheet = (
        Path(__file__).resolve().parents[2]
        / 'eventyay/static/orga/css/speaker_vouchers.css'
    )

    subject = 'A' * 200 if stacked else 'Speaker voucher email'

    page = tmp_path / 'vouchers.html'

    page.write_text(
        f"""<!doctype html>
        <meta charset="utf-8">
        <link rel="stylesheet" href="{stylesheet.as_uri()}">

        <div class="speaker-vouchers-page">
          <div class="speaker-vouchers-layout">
            <div class="speaker-vouchers-main">

              <form id="speaker-voucher-settings-form">

                <div class="form-group row speaker-voucher-row">
                  <label class="col-md-3 speaker-voucher-label">
                    Voucher batch
                  </label>

                  <div class="col-md-9">
                    <div class="speaker-voucher-batch-row">
                      <select class="form-control">
                        <option>Select a voucher batch</option>
                      </select>

                      <a class="btn speaker-voucher-batch-create"
                         href="#">
                        Create a new batch
                      </a>
                    </div>

                    <p class="speaker-voucher-help">
                      Select a voucher batch to send codes to speakers.
                    </p>
                  </div>
                </div>

                <div class="form-group row speaker-voucher-row">
                  <label class="col-md-3 speaker-voucher-label">
                    Speaker voucher
                  </label>

                  <div class="col-md-9">
                    <p class="speaker-voucher-email-subject">
                      {subject}
                    </p>

                    <div class="speaker-voucher-email-actions">
                      <a class="btn" href="#">Edit template</a>
                    </div>
                  </div>
                </div>

              </form>
            </div>

            <aside class="speaker-vouchers-aside">
              How it works
            </aside>

          </div>
        </div>
        """,
        encoding='utf-8',
    )

    harness = tmp_path / 'index.html'

    harness.write_text(
        f'<!doctype html><iframe src="vouchers.html" '
        f'width="{width}" height="667"></iframe>'
        '<script src="measure.js"></script>',
        encoding='utf-8',
    )

    (tmp_path / 'measure.js').write_text(
        f"""
        window.addEventListener('load', () => {{
            const frame = document.querySelector('iframe');
            const page = frame.contentDocument;
            const win = frame.contentWindow;
            const expectedStacked = {str(stacked).lower()};

            const rows = [
                ...page.querySelectorAll('.speaker-voucher-row')
            ];

            const errors = [];

            if (win.innerWidth !== {width}) {{
                errors.push('Unexpected viewport width');
            }}

            for (const row of rows) {{
                const label = row.querySelector('.col-md-3');
                const content = row.querySelector('.col-md-9');

                const rowRect = row.getBoundingClientRect();
                const labelRect = label.getBoundingClientRect();
                const contentRect = content.getBoundingClientRect();

                const direction = win.getComputedStyle(row).flexDirection;

                if (expectedStacked) {{
                    if (direction !== 'column') {{
                        errors.push('Row is not stacked');
                    }}

                    if (contentRect.top < labelRect.bottom - 1) {{
                        errors.push('Content overlaps label');
                    }}

                    if (Math.abs(contentRect.width - rowRect.width) > 1) {{
                        errors.push('Content is not full width');
                    }}
                }} else {{
                    if (direction !== 'row') {{
                        errors.push('Desktop row is not horizontal');
                    }}

                    if (contentRect.left < labelRect.right - 1) {{
                        errors.push('Desktop columns are misaligned');
                    }}
                }}

                if (contentRect.right > rowRect.right + 1) {{
                    errors.push('Content overflows row');
                }}

                if (content.scrollWidth > content.clientWidth + 1) {{
                    errors.push('Content has horizontal overflow');
                }}
            }}

            const selectors = [
                '.speaker-voucher-batch-row select',
                '.speaker-voucher-batch-create',
                '.speaker-voucher-help',
                '.speaker-voucher-email-subject',
                '.speaker-voucher-email-actions'
            ];

            for (const selector of selectors) {{
                const element = page.querySelector(selector);
                const bounds = element.getBoundingClientRect();
                const column = element.closest('.col-md-9');
                const columnBounds = column.getBoundingClientRect();

                if (
                    bounds.width === 0 ||
                    bounds.left < columnBounds.left - 1 ||
                    bounds.right > columnBounds.right + 1
                ) {{
                    errors.push(selector + ' exceeds its column');
                }}

                if (element.scrollWidth > element.clientWidth + 1) {{
                    errors.push(selector + ' has horizontal overflow');
                }}
            }}

            const layout = page.querySelector('.speaker-vouchers-layout');
            const columns = win.getComputedStyle(layout)
                .gridTemplateColumns.split(' ').length;

            if (columns !== (expectedStacked ? 1 : 2)) {{
                errors.push('Unexpected grid column count');
            }}

            if (
                page.documentElement.scrollWidth >
                page.documentElement.clientWidth + 1
            ) {{
                errors.push('Page has horizontal overflow');
            }}

            document.body.textContent = errors.length
                ? 'Layout failure: ' + JSON.stringify(errors)
                : 'Responsive layout passed';
        }});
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

    assert '<body>Responsive layout passed</body>' in result.stdout, result.stdout
