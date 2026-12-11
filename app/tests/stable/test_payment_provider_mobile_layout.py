import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.mark.parametrize('name', ['Stripe', 'An unusually long payment provider name that wraps on mobile'])
def test_payment_provider_controls_and_help_fit_at_mobile_width(tmp_path, name):
    browser = (
        shutil.which('google-chrome')
        or shutil.which('chromium')
        or shutil.which('chrome.exe')
    )
    if browser is None:
        pytest.skip('Chrome or Chromium is required for the payment provider layout test')

    stylesheet = (
        Path(__file__).resolve().parents[2]
        / 'eventyay/static/pretixcontrol/css/payment-providers.css'
    )
    page = tmp_path / 'payment.html'
    page.write_text(
        f"""<!doctype html>
        <link rel="stylesheet" href="{stylesheet.as_uri()}">
        <div class="payment-providers-grid">
          <div class="payment-provider-card">
            <div class="provider-body">
              <div class="provider-logo"></div>
              <div class="provider-content">
                <div class="provider-row-title">
                  <div class="provider-name-group">
                    <span class="provider-name">{name}</span>
                    <div class="provider-help-details" tabindex="0">
                      <span class="provider-help-btn">?</span>
                      <div class="provider-help-panel">Payment provider help</div>
                    </div>
                  </div>
                  <div class="provider-row-right">
                    <span class="provider-badge">Not connected</span>
                    <span class="provider-badge">Disabled</span>
                    <a class="provider-settings-btn" href="#">Settings</a>
                  </div>
                </div>
              </div>
            </div>
          </div>
        </div>
        """,
        encoding='utf-8',
    )
    harness = tmp_path / 'index.html'
    harness.write_text(
        '<!doctype html><iframe src="payment.html" width="375" height="667"></iframe>'
        '<script src="measure.js"></script>',
        encoding='utf-8',
    )
    (tmp_path / 'measure.js').write_text(
        """
        window.addEventListener('load', () => {
            const frame = document.querySelector('iframe');
            const page = frame.contentDocument;
            page.querySelector('.provider-help-details').focus();
            const grid = page.querySelector('.payment-providers-grid').getBoundingClientRect();
            const selectors = [
                '.payment-provider-card',
                '.provider-badge',
                '.provider-settings-btn',
                '.provider-help-panel',
            ];
            const clipped = selectors.filter(selector => {
                const elements = [...page.querySelectorAll(selector)];
                return !elements.length || elements.some(element => {
                    const bounds = element.getBoundingClientRect();
                    return bounds.width === 0 || bounds.left < grid.left - 1 ||
                        bounds.right > grid.right + 1;
                });
            });
            const viewportWidth = page.documentElement.clientWidth;
            const gridFits = grid.left >= -1 && grid.right <= viewportWidth + 1;
            const layoutFits = frame.contentWindow.innerWidth === 375 &&
                gridFits && clipped.length === 0;

            document.body.textContent = layoutFits
                ? 'Mobile layout fits'
                : 'Mobile layout failure: ' + JSON.stringify({ gridFits, clipped });
        });
        """,
        encoding='utf-8',
    )
    result = subprocess.run(
        [browser, '--headless', '--disable-dev-shm-usage', '--allow-file-access-from-files',
         f'--user-data-dir={tmp_path / "chrome"}', '--dump-dom', harness.as_uri()],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    assert '<body>Mobile layout fits</body>' in result.stdout, result.stdout
