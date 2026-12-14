import shutil
import subprocess
from pathlib import Path

import pytest
import sass


SCSS_DIR = Path(__file__).resolve().parents[2] / 'eventyay/static/pretixcontrol/scss'


def test_auth_page_flash_message_is_centered_above_form(tmp_path):
    browser = shutil.which('google-chrome') or shutil.which('chromium') or shutil.which('chrome.exe')
    if browser is None:
        pytest.skip('Chrome or Chromium is required for the auth flash message layout test')

    # Auth pages load auth.scss and then main.scss, which imports the theme again.
    stylesheet = tmp_path / 'auth.css'
    stylesheet.write_text(
        '\n'.join(sass.compile(filename=str(SCSS_DIR / name)) for name in ('auth.scss', 'main.scss')),
        encoding='utf-8',
    )
    (tmp_path / 'page.html').write_text(
        """<!doctype html>
        <link rel="stylesheet" href="auth.css">
        <div class="container">
          <div class="alert alert-dismissible alert-info">
            <button type="button" class="close">&times;</button>
            <div class="flash-message-text">We have sent you an e-mail containing further instructions.</div>
          </div>
          <form class="form-signin"><h3>Password recovery</h3></form>
        </div>
        """,
        encoding='utf-8',
    )
    harness = tmp_path / 'index.html'
    harness.write_text(
        '<!doctype html><iframe src="page.html" width="1280" height="600"></iframe><script src="measure.js"></script>',
        encoding='utf-8',
    )
    (tmp_path / 'measure.js').write_text(
        """
        window.addEventListener('load', () => {
            const page = document.querySelector('iframe').contentDocument;
            const alert = page.querySelector('.alert').getBoundingClientRect();
            const form = page.querySelector('.form-signin').getBoundingClientRect();
            const centered = Math.abs(alert.left - form.left) <= 1 && Math.abs(alert.right - form.right) <= 1;
            document.body.textContent = centered
                ? 'Flash message is centered'
                : 'Flash message misaligned: ' + JSON.stringify({
                    alert: [alert.left, alert.right],
                    form: [form.left, form.right],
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
    assert '<body>Flash message is centered</body>' in result.stdout, result.stdout
