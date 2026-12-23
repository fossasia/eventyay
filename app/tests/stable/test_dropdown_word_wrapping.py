import json
import math
import shutil
import subprocess
from pathlib import Path

import pytest
import sass


STATIC = Path(__file__).resolve().parents[2] / 'eventyay/static'
CONTROL_CSS = sass.compile(filename=str(STATIC / 'pretixcontrol/scss/main.scss'))
LABELS = (
    'Confirmed speakers',
    'Missing biography',
    'Missing speaker photo',
    'Non-accepted submitters',
    'Fehlende Angaben zur Sprecherbiografie',
)
MACOS_CHROME = Path('/Applications/Google Chrome.app/Contents/MacOS/Google Chrome')
WRAP_FILES = (
    STATIC / 'common/css/_dropdown.css',
    STATIC / 'common/css/_forms.css',
    STATIC / 'common/css/searchable-select.css',
    STATIC / 'pretixbase/scss/_theme.scss',
    STATIC / 'pretixcontrol/scss/_sb-admin-2.scss',
    STATIC / 'pretixcontrol/scss/main.scss',
    STATIC / 'typeahead/typeahead.scss',
)


def find_browser() -> str | None:
    for name in ('google-chrome', 'chromium', 'chrome.exe', 'google-chrome-stable'):
        browser = shutil.which(name)
        if browser:
            return browser
    if MACOS_CHROME.exists():
        return str(MACOS_CHROME)
    return None


def test_dropdown_wrapping_css_keeps_words_intact() -> None:
    dropdown_css = (STATIC / 'common/css/_dropdown.css').read_text(encoding='utf-8')
    assert 'overflow-wrap: break-word' in dropdown_css
    shifted_rule = dropdown_css.split('dropdown-viewport-shifted {', 1)[1].split('}', 1)[0]
    assert 'left: var(--dropdown-viewport-left)' in shifted_rule
    assert '!important' not in shifted_rule
    main_scss = (STATIC / 'pretixcontrol/scss/main.scss').read_text(encoding='utf-8')
    select2_block = main_scss.split('.select2-dropdown {', 1)[1].split('}', 1)[0]
    assert 'width: max-content' in select2_block
    assert '!important' not in select2_block
    assert '--select2-field-width' in CONTROL_CSS
    wrapping_selectors = (
        'select2-selection__rendered',
        'select2-results__option',
        'event-name-full',
        'dropdown-menu:where',
        'tt-suggestion',
        'choices__item',
        'searchable-select__value',
        'dropdown-item',
    )
    for path in WRAP_FILES:
        text = path.read_text(encoding='utf-8')
        assert '100vw - 16px' not in text, path.name
        if path.name == 'main.scss':
            for block in text.split('}'):
                if any(token in block for token in wrapping_selectors):
                    assert 'overflow-wrap: anywhere' not in block, path.name
            continue
        assert 'overflow-wrap: anywhere' not in text, path.name


@pytest.mark.parametrize(
    ('width', 'direction', 'zoom'),
    [(320, 'ltr', 1), (1024, 'ltr', 1), (320, 'rtl', 1), (1024, 'ltr', 1.5), (640, 'rtl', 2)],
)
def test_dropdown_labels_wrap_and_fit_viewport(tmp_path: Path, width: int, direction: str, zoom: float) -> None:
    browser = find_browser()
    if browser is None:
        pytest.skip('Chrome or Chromium is required for the dropdown layout test')

    # Chromium stores page zoom as powers of 1.2 in the default profile partition.
    profile = tmp_path / 'chrome' / 'Default'
    profile.mkdir(parents=True)
    preferences = {'partition': {'default_zoom_level': {'x': math.log(zoom, 1.2)}}}
    (profile / 'Preferences').write_text(json.dumps(preferences), encoding='utf-8')

    options = ''.join(
        f'<option value="{index}"{" selected" if index == 2 else ""}>{label}</option>'
        for index, label in enumerate(LABELS)
    )
    stylesheet_paths = (
        'vendored/choices/choices.min.css',
        'common/css/_forms.css',
        'common/css/_dropdown.css',
        'common/css/searchable-select.css',
    )
    styles = ''.join(f'<link rel="stylesheet" href="{(STATIC / path).as_uri()}">' for path in stylesheet_paths)
    (tmp_path / 'control.css').write_text(CONTROL_CSS, encoding='utf-8')
    fixture = tmp_path / 'dropdowns.html'
    fixture.write_text(
        f"""<!doctype html>
        <html dir="{direction}" data-zoom="{zoom}">
        <meta charset="utf-8">
        <link rel="stylesheet" href="control.css" media="not all" id="control">
        {styles}
        <style>
          * {{ box-sizing: border-box; }}
          body {{ font-family: Arial, sans-serif; font-size: 16px; margin: 12px; }}
          body {{ min-height: 150vh; }}
          .fixture {{ width: 150px; margin-inline-start: auto; margin-bottom: 20px; }}
        </style>
        <div class="fixture">
          <select id="choices" multiple>{options}</select>
        </div>
        <div class="fixture">
          <select id="single"><option value="de">Fehlende Angaben zur Person</option></select>
        </div>
        <div class="fixture">
          <select id="searchable" data-searchable-select>{options}</select>
        </div>
        <div class="fixture">
          <details class="dropdown">
            <summary>Actions</summary>
            <div class="dropdown-content">
              <a class="dropdown-item" href="#">Missing speaker photo</a>
              <a class="dropdown-item" href="#">Fehlende Angaben zur Sprecherbiografie</a>
            </div>
          </details>
        </div>
        <div class="fixture dropdown" id="bootstrap" hidden>
          <button class="dropdown-toggle">Actions</button>
          <ul class="dropdown-menu"><li><a href="#">{LABELS[4]}</a></li></ul>
        </div>
        <div class="fixture" id="typeahead" hidden>
          <span class="twitter-typeahead" style="position:relative;display:inline-block">
            <input class="tt-input" style="width:100%">
            <div class="tt-menu" style="display:block">
              <div class="tt-suggestion">{LABELS[4]}</div>
            </div>
          </span>
        </div>
        <template id="select2">
          <span class="select2-container select2-container--bootstrap" style="position:absolute;right:12px">
            <span class="select2-dropdown" style="width: 110px">
              <ul class="select2-results__options" id="demo-results">
                <li class="select2-results__option">{LABELS[4]}</li>
              </ul>
            </span>
          </span>
        </template>
        <script src="{(STATIC / 'vendored/choices/choices.min.js').as_uri()}"></script>
        <script src="{(STATIC / 'common/js/searchable-select.js').as_uri()}" type="module"></script>
        <script src="{(STATIC / 'common/js/dropdown.js').as_uri()}" type="module"></script>
        <script src="measure.js" type="module"></script>
        """,
        encoding='utf-8',
    )
    (tmp_path / 'measure.js').write_text(
        r"""
        // Headless Chrome's virtual-time budget advances timers, but may not
        // deliver animation frames when dumping the DOM from a local fixture.
        window.requestAnimationFrame = callback => window.setTimeout(
            () => callback(performance.now()), 16);
        window.cancelAnimationFrame = id => window.clearTimeout(id);

        const assert = (condition, message) => {
            if (!condition) throw new Error(message);
        };

        const nextFrame = () => new Promise(resolve => {
            requestAnimationFrame(() => requestAnimationFrame(resolve));
        });

        function assertWrapping(element) {
            const style = getComputedStyle(element);
            assert(style.wordBreak === 'normal', 'Word breaking: ' + element.textContent);
            assert(style.whiteSpace === 'normal', 'No wrapping: ' + element.textContent);
            assert(element.scrollWidth <= element.clientWidth + 1, 'Clipped: ' + element.textContent);
        }

        function assertWordsStayTogether(element) {
            const walker = document.createTreeWalker(element, NodeFilter.SHOW_TEXT);
            let node;
            while ((node = walker.nextNode())) {
                for (const word of node.textContent.matchAll(/\p{L}+/gu)) {
                    const range = document.createRange();
                    range.setStart(node, word.index);
                    range.setEnd(node, word.index + word[0].length);
                    assert(range.getClientRects().length === 1, 'Split word: ' + word[0]);
                }
            }
        }

        function assertSelectedLabel(item, label) {
            assert(item.textContent.includes(label), 'Missing selection: ' + label);
            assertWrapping(item);
            assertWordsStayTogether(item);
            assert(item.scrollHeight <= item.clientHeight + 1, 'Clipped selection: ' + label);
        }

        function assertPanel(panel, triggerWidth, optionSelector, labels) {
            const bounds = panel.getBoundingClientRect();
            const viewport = document.documentElement.clientWidth;
            assert(bounds.width > triggerWidth, 'Menu did not grow beyond the field');
            const left = document.documentElement.getBoundingClientRect().left;
            assert(bounds.left >= left + 7 && bounds.right <= left + viewport - 7, 'Menu outside viewport');
            assert(document.documentElement.scrollWidth <= viewport + 1, 'Horizontal scrolling');
            const items = Array.from(panel.querySelectorAll(optionSelector))
                .filter(item => item.getBoundingClientRect().width > 0);
            assert(items.length === labels.length, 'Unexpected number of options: ' + items.length);
            for (const [index, item] of items.entries()) {
                assert(item.innerText.trim() === labels[index], 'Expected option: ' + labels[index]);
                assertWrapping(item);
                assertWordsStayTogether(item);
            }
        }

        window.addEventListener('load', async () => {
            try {
                const zoom = Number(document.documentElement.dataset.zoom);
                assert(Math.abs(devicePixelRatio - zoom) < 0.01, 'Browser did not apply zoom: ' + zoom);
                const labels = Array.from(document.querySelectorAll('#searchable option'), option => option.text);
                const choices = new Choices(document.querySelector('#choices'), {
                    itemSelectText: '', removeItemButton: true, allowHTML: false, shouldSort: false,
                    removeItemButtonAlignLeft: true, removeItemIconText: '×',
                });
                const choicesField = document.querySelector('.choices');
                new Choices(document.querySelector('#single'), { allowHTML: false });
                const single = document.querySelector('.choices__list--single .choices__item');
                assertSelectedLabel(single, 'Fehlende Angaben zur Person');
                const selectedText = document.createRange();
                selectedText.selectNodeContents(single);
                assert(selectedText.getClientRects().length > 1, 'Expected a multiline translated selection');
                choices.showDropdown(true);
                await nextFrame();
                assertPanel(choicesField.querySelector('.choices__list--dropdown'),
                    choicesField.clientWidth, '.choices__item--choice', labels.filter((_, i) => i !== 2));
                const input = choicesField.querySelector('.choices__input--cloned');
                input.focus();
                input.value = labels[1];
                input.dispatchEvent(new Event('input', { bubbles: true }));
                input.dispatchEvent(new KeyboardEvent('keyup', { key: 'y', bubbles: true }));
                await nextFrame();
                const filtered = choicesField.querySelector('.choices__item--choice');
                assert(filtered.innerText.trim() === labels[1], 'Choices filter failed');
                filtered.dispatchEvent(new MouseEvent('mousedown', { bubbles: true }));
                await nextFrame();
                assertPanel(choicesField.querySelector('.choices__list--dropdown'),
                    choicesField.clientWidth, '.choices__item--choice', [labels[0], labels[3], labels[4]]);
                const chips = choicesField.querySelectorAll('.choices__list--multiple .choices__item');
                assert(chips.length === 2, 'Expected two selected values');
                assertSelectedLabel(chips[0], labels[2]);
                assertSelectedLabel(chips[1], labels[1]);
                for (const chip of chips) {
                    const button = chip.querySelector('button').getBoundingClientRect();
                    const bounds = chip.getBoundingClientRect();
                    assert(button.width > 0 && button.left >= bounds.left && button.right <= bounds.right,
                        'Remove button outside chip');
                }
                chips[1].querySelector('button').dispatchEvent(new MouseEvent('mousedown', { bubbles: true }));
                assert(choices.getValue(true).join() === '2', 'Removing a chip changed the wrong selection');
                choices.hideDropdown(true);
                await nextFrame();

                const searchable = document.querySelector('.searchable-select');
                const toggle = searchable.querySelector('.searchable-select__toggle');
                assertSelectedLabel(searchable.querySelector('.searchable-select__value'), labels[2]);
                searchable.style.marginTop = '500px';
                toggle.scrollIntoView({ block: 'end' });
                toggle.click();
                await nextFrame();
                assertPanel(searchable.querySelector('.searchable-select__panel'),
                    toggle.clientWidth, '.searchable-select__option', labels);
                const search = searchable.querySelector('input[type=search]');
                assert(document.activeElement === search && search.getBoundingClientRect().bottom <= innerHeight,
                    'Focused search is offscreen');
                search.value = 'Missing biography';
                search.dispatchEvent(new Event('input', { bubbles: true }));
                search.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));
                assert(document.querySelector('#searchable').value === '1', 'Keyboard selection failed');
                assert(toggle.textContent.includes('Missing biography'), 'Selected label not updated');

                const details = document.querySelector('details');
                details.open = true;
                await nextFrame();
                assertPanel(details.querySelector('.dropdown-content'),
                    details.clientWidth, '.dropdown-item', [labels[2], labels[4]]);

                details.open = false;
                document.querySelector('#control').media = 'all';
                const bootstrap = document.querySelector('#bootstrap');
                bootstrap.hidden = false;
                bootstrap.classList.add('open');
                bootstrap.querySelector('button').click();
                await nextFrame();
                assertPanel(bootstrap.querySelector('.dropdown-menu'), bootstrap.clientWidth, 'a', [labels[4]]);
                bootstrap.hidden = true;
                bootstrap.classList.remove('open');

                const typeahead = document.querySelector('#typeahead');
                typeahead.hidden = false;
                const query = typeahead.querySelector('input');
                const suggestions = typeahead.querySelector('.tt-menu');
                query.focus();
                await nextFrame();
                assertPanel(suggestions, query.offsetWidth, '.tt-suggestion', [labels[4]]);
                const legacyMenu = suggestions.cloneNode(true);
                legacyMenu.className = 'tt-dropdown-menu';
                legacyMenu.removeAttribute('style');
                legacyMenu.style.display = 'block';
                suggestions.replaceWith(legacyMenu);
                query.dispatchEvent(new Event('input', { bubbles: true }));
                await nextFrame();
                assertPanel(legacyMenu, query.offsetWidth, '.tt-suggestion', [labels[4]]);
                typeahead.hidden = true;

                const container = document.querySelector('#select2').content.firstElementChild;
                document.body.append(container);
                container.classList.add('select2-container--open');
                container.click();
                await nextFrame();
                const menu = container.querySelector('.select2-dropdown');
                assertPanel(menu, 110, '.select2-results__option', [labels[4]]);
                menu.querySelector('li').textContent = 'All';
                assert(menu.offsetWidth >= 110, 'Select2 menu shrank below the field width');

                if (innerWidth > 800) {
                    const field = document.createElement('span');
                    field.className = 'select2-container';
                    field.style.cssText = 'position: absolute; top: 500px; left: 12px; width: 110px';
                    field.innerHTML = '<span class="select2-selection" aria-owns="demo-results">All</span>';
                    document.body.append(field);
                    menu.classList.add('select2-dropdown--above');
                    menu.querySelector('li').textContent = labels[4].repeat(3);
                    const originalHeight = menu.offsetHeight;
                    container.style.top = (field.offsetTop - originalHeight) + 'px';
                    window.frameElement.width = '320';
                    window.dispatchEvent(new Event('resize'));
                    await nextFrame();
                    assert(menu.offsetHeight > originalHeight, 'Expected results to wrap on resize');
                    const gap = field.getBoundingClientRect().top - menu.getBoundingClientRect().bottom;
                    assert(Math.abs(gap) < 1, 'Above-field menu not aligned after resize');
                }

                window.parent.postMessage('Dropdown layout checks passed', '*');
            } catch (error) {
                window.parent.postMessage('Dropdown layout failure: ' + error.message, '*');
            }
        });
        """,
        encoding='utf-8',
    )
    harness = tmp_path / 'index.html'
    (tmp_path / 'result.js').write_text(
        """const timeout = window.setTimeout(() => {
            document.body.textContent = 'Dropdown layout checks did not report a result';
        }, 4500);
        window.addEventListener('message', event => {
            window.clearTimeout(timeout);
            document.body.textContent = event.data;
        }, { once: true });""",
        encoding='utf-8',
    )
    harness.write_text(
        '<script type="module" src="result.js"></script>'
        f'<iframe src="dropdowns.html" width="{round(width / zoom)}" height="{round(640 / zoom)}"></iframe>',
        encoding='utf-8',
    )
    result = subprocess.run(
        [
            browser,
            '--headless',
            '--force-device-scale-factor=1',
            '--disable-dev-shm-usage',
            '--allow-file-access-from-files',
            '--virtual-time-budget=5000',
            f'--user-data-dir={tmp_path / "chrome"}',
            '--dump-dom',
            harness.as_uri(),
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert '<body>Dropdown layout checks passed</body>' in result.stdout, result.stdout


def test_video_dropdown_sources_wrap_labels() -> None:
    video_root = Path(__file__).resolve().parents[2] / 'eventyay/webapp/video/src/components'
    for name in (
        'AppBar.vue',
        'AppDropdownContent.vue',
        'AudioTranslationDropdown.vue',
        'MenuDropdown.vue',
        'VideoProviderDropdown.vue',
    ):
        text = (video_root / name).read_text(encoding='utf-8')
        assert 'overflow-wrap: break-word' in text, name
        assert 'overflow-wrap: anywhere' not in text, name
