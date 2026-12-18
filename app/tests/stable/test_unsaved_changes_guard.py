import shutil
import subprocess
from datetime import timedelta
from pathlib import Path

import pytest
from django.urls import reverse
from django.utils.timezone import now
from django_scopes import scope

from eventyay.base.models import User
from eventyay.base.services.organizer_creation import create_core_team
from eventyay.plugins.badges.models import BadgeLayout


STATIC_ROOT = Path(__file__).resolve().parents[2] / 'eventyay' / 'static'


def test_no_native_beforeunload_unsaved_warnings_remain():
    """Ensure native beforeunload unsaved-changes prompts are removed while non-warning handlers stay intact."""
    for rel_path in (
        'common/js/unsavedChanges.js',
        'common/js/formTools.js',
        'pretixcontrol/js/ui/main.js',
        'pretixcontrol/js/ui/editor.js',
        'pretixbase/js/asynctask.js',
    ):
        source = (STATIC_ROOT / rel_path).read_text(encoding='utf-8')
        assert 'areYouSure' not in source, f'Unexpected areYouSure reference in {rel_path}'
        assert 'are-you-sure' not in source, f'Unexpected are-you-sure reference in {rel_path}'
        if rel_path != 'common/js/unsavedChanges.js':
            assert 'beforeunload' not in source, f'Unexpected beforeunload reference in {rel_path}'
            assert 'onbeforeunload' not in source, f'Unexpected onbeforeunload reference in {rel_path}'

    assert not (STATIC_ROOT / 'are-you-sure' / 'jquery.are-you-sure.js').exists()

    # Unrelated handlers for autosave, cleanup, and interface state must be preserved.
    assert "addEventListener('beforeunload', saveFormData)" in (
        STATIC_ROOT / 'cfp' / 'js' / 'formAutoSave.js'
    ).read_text(encoding='utf-8')
    assert "addEventListener('beforeunload'" in (STATIC_ROOT / 'pretixcontrol' / 'js' / 'bulk-refund.js').read_text(
        encoding='utf-8'
    )
    assert "$(window).on('beforeunload'" in (STATIC_ROOT / 'pretixcontrol' / 'js' / 'sb-admin-2.js').read_text(
        encoding='utf-8'
    )


def test_centralized_unsaved_changes_guard_behavior():
    node = shutil.which('node')
    assert node, 'Node.js is required to test unsavedChanges.js behavior.'

    unsaved_js = STATIC_ROOT / 'common' / 'js' / 'unsavedChanges.js'
    danger_js = STATIC_ROOT / 'eventyay-common' / 'js' / 'danger-zone-navigation.js'
    orga_main_js = STATIC_ROOT / 'orga' / 'js' / 'main.js'

    node_script = r"""
const assert = require('assert');
const fs = require('fs');
const vm = require('vm');

function createHarness() {
    const docListeners = {};
    const winListeners = {};
    const dialogCalls = [];
    let nextConfirmResult = true;
    let navigatedTo = null;
    const elementsById = {};

    function makeAttrs(initial = {}) {
        const map = new Map();
        for (const [k, v] of Object.entries(initial)) {
            if (v !== undefined && v !== null) map.set(k, String(v));
        }
        return map;
    }

    function makeClassList(initial = []) {
        const set = new Set(initial);
        return {
            add: (...cls) => cls.forEach((c) => set.add(c)),
            remove: (...cls) => cls.forEach((c) => set.delete(c)),
            toggle: (c, force) => {
                if (force === undefined) {
                    if (set.has(c)) set.delete(c); else set.add(c);
                } else if (force) {
                    set.add(c);
                } else {
                    set.delete(c);
                }
            },
            contains: (c) => set.has(c),
        };
    }

    function matchesSingleSelector(el, sel) {
        sel = sel.trim();
        if (!sel) return false;
        if (sel === 'form') return el.tagName === 'FORM';
        if (sel === 'input') return el.tagName === 'INPUT';
        if (sel === 'select') return el.tagName === 'SELECT';
        if (sel === 'textarea') return el.tagName === 'TEXTAREA';
        if (sel === 'a[href]') return el.tagName === 'A' && el.hasAttribute('href');
        if (sel.startsWith('#')) return el.id === sel.slice(1);
        if (sel.startsWith('.')) return el.classList.contains(sel.slice(1));
        if (sel.startsWith('[')) {
            const inner = sel.slice(1, -1);
            const eqIdx = inner.indexOf('=');
            if (eqIdx === -1) return el.hasAttribute(inner);
            const attrName = inner.slice(0, eqIdx);
            const attrVal = inner.slice(eqIdx + 1).replace(/^['"]|['"]$/g, '');
            return el.getAttribute(attrName) === attrVal;
        }
        if (sel === 'input[type="submit"]' || sel === 'input[type=submit]') {
            return el.tagName === 'INPUT' && el.getAttribute('type') === 'submit';
        }
        if (sel === 'input[type="reset"]') {
            return el.tagName === 'INPUT' && el.getAttribute('type') === 'reset';
        }
        if (sel === 'button[type="submit"]') {
            return el.tagName === 'BUTTON' && el.getAttribute('type') === 'submit';
        }
        if (sel === 'button:not([type="button"]):not([type="reset"])') {
            const t = (el.getAttribute('type') || '').toLowerCase();
            return el.tagName === 'BUTTON' && t !== 'button' && t !== 'reset';
        }
        if (sel === 'input[type="hidden"][name="action"][value="export"]') {
            return (
                el.tagName === 'INPUT' &&
                el.getAttribute('type') === 'hidden' &&
                el.getAttribute('name') === 'action' &&
                el.getAttribute('value') === 'export'
            );
        }
        if (sel === 'label[for]') {
            return el.tagName === 'LABEL' && el.hasAttribute('for');
        }
        if (sel === 'button') return el.tagName === 'BUTTON';
        return false;
    }

    function matchesSelector(el, selector) {
        return selector.split(',').some((part) => matchesSingleSelector(el, part));
    }

    function collectAll(root, out = []) {
        for (const child of root.children) {
            out.push(child);
            collectAll(child, out);
        }
        return out;
    }

    function makeElement(tagName, opts = {}) {
        const attrs = makeAttrs(opts.attrs || {});
        if (opts.id) attrs.set('id', opts.id);
        if (opts.name) attrs.set('name', opts.name);
        if (opts.type) attrs.set('type', opts.type);
        if (opts.method) attrs.set('method', opts.method);
        if (opts.href !== undefined) attrs.set('href', opts.href);
        if (opts.value !== undefined && opts.type === 'hidden') attrs.set('value', opts.value);

        const el = {
            tagName: tagName.toUpperCase(),
            id: opts.id || '',
            name: opts.name || '',
            value: opts.value !== undefined ? opts.value : '',
            checked: Boolean(opts.checked),
            disabled: Boolean(opts.disabled),
            multiple: Boolean(opts.multiple),
            options: opts.options || [],
            files: opts.files || null,
            parentElement: null,
            children: [],
            form: opts.form || null,
            classList: makeClassList(opts.classes || []),
            dataset: opts.dataset || {},
            getAttribute: (k) => (attrs.has(k) ? attrs.get(k) : null),
            setAttribute: (k, v) => attrs.set(k, String(v)),
            hasAttribute: (k) => attrs.has(k),
            matches: (sel) => matchesSelector(el, sel),
            closest: (sel) => {
                let cur = el;
                while (cur) {
                    if (matchesSelector(cur, sel)) return cur;
                    cur = cur.parentElement;
                }
                return null;
            },
            querySelectorAll: (sel) => collectAll(el).filter((c) => matchesSelector(c, sel)),
            querySelector: (sel) => collectAll(el).find((c) => matchesSelector(c, sel)) || null,
            appendChild: (child) => {
                child.parentElement = el;
                if (el.tagName === 'FORM' && !child.form) child.form = el;
                el.children.push(child);
                return child;
            },
            addEventListener: (type, cb) => {
                el._listeners = el._listeners || {};
                (el._listeners[type] = el._listeners[type] || []).push(cb);
            },
            removeEventListener: () => {},
            focus: () => {},
        };
        if (tagName.toUpperCase() === 'A' && opts.href !== undefined) {
            el.href = opts.href.startsWith('http')
                ? opts.href
                : new URL(opts.href, 'https://testserver/current/page').href;
        }
        if (el.id) elementsById[el.id] = el;
        return el;
    }

    function findById(root, id) {
        if (!id) return null;
        if (root.id === id) return root;
        for (const child of root.children) {
            const hit = findById(child, id);
            if (hit) return hit;
        }
        return null;
    }

    const rootBody = makeElement('body');
    const confirmDialogEl = makeElement('dialog', { id: 'pretix-confirm-dialog' });
    rootBody.appendChild(confirmDialogEl);

    const sandbox = {
        console,
        URL,
        Promise,
        Set,
        Map,
        WeakMap,
        WeakSet,
        queueMicrotask,
        gettext: (s) => s,
        window: null,
        document: {
            readyState: 'complete',
            body: rootBody,
            documentElement: rootBody,
            getElementById: (id) => findById(rootBody, id),
            querySelectorAll: (sel) => rootBody.querySelectorAll(sel),
            querySelector: (sel) => rootBody.querySelector(sel),
            createElement: (tag) => makeElement(tag),
            addEventListener: (type, cb) => {
                (docListeners[type] = docListeners[type] || []).push(cb);
            },
        },
        location: {
            href: 'https://testserver/current/page',
            assign: (url) => { navigatedTo = url; },
        },
        showConfirmDialog: (opts) => {
            dialogCalls.push(opts);
            return Promise.resolve(nextConfirmResult);
        },
        addEventListener: (type, cb) => {
            (winListeners[type] = winListeners[type] || []).push(cb);
        },
    };
    sandbox.window = sandbox;
    sandbox.window.location = sandbox.location;

    function dispatchDoc(type, eventObj) {
        for (const cb of (docListeners[type] || [])) {
            cb(eventObj);
        }
    }

    function dispatchWin(type, eventObj = {}) {
        for (const cb of (winListeners[type] || [])) {
            cb(eventObj);
        }
    }

    function addToDom(el) {
        rootBody.appendChild(el);
        return el;
    }

    return {
        sandbox,
        makeElement,
        addToDom,
        dispatchDoc,
        dispatchWin,
        getDialogCalls: () => dialogCalls,
        setNextConfirm: (val) => { nextConfirmResult = val; },
        getNavigatedTo: () => navigatedTo,
        resetNav: () => { navigatedTo = null; dialogCalls.length = 0; },
        confirmDialogEl,
    };
}

function clickLink(harness, linkEl, extra = {}) {
    let prevented = false;
    harness.dispatchDoc('click', {
        target: linkEl,
        button: 0,
        defaultPrevented: false,
        metaKey: false,
        ctrlKey: false,
        shiftKey: false,
        altKey: false,
        preventDefault() { prevented = true; this.defaultPrevented = true; },
        ...extra,
    });
    return prevented;
}

const unsavedCode = fs.readFileSync(process.argv[1], 'utf8');
const dangerCode = fs.readFileSync(process.argv[2], 'utf8');
const orgaMainCode = fs.readFileSync(process.argv[3], 'utf8');

async function runTests() {
    // 1. Clean form + programmatic setup changes do NOT prompt.
    {
        const h = createHarness();
        const form = h.makeElement('form', { method: 'post' });
        const input = h.makeElement('input', { type: 'text', name: 'title', value: 'Initial', form });
        const btn = h.makeElement('button', { attrs: { type: 'submit' }, form });
        const link = h.makeElement('a', { href: '/next' });
        form.appendChild(input);
        form.appendChild(btn);
        h.addToDom(form);
        h.addToDom(link);

        vm.runInNewContext(unsavedCode, h.sandbox);

        // Simulate setup script mutating field & dispatching untrusted change.
        input.value = 'AdjustedByWidget';
        h.dispatchDoc('change', { target: input, isTrusted: false });
        h.dispatchWin('eventyay:toastui-ready');

        assert.strictEqual(h.sandbox.eventyayUnsavedChanges.hasUnsavedChanges(), false);
        assert.strictEqual(clickLink(h, link), false);
        assert.strictEqual(h.getDialogCalls().length, 0);
    }

    // 2. Trusted user edit triggers application-level dialog on navigation; restoring value clears dirty.
    {
        const h = createHarness();
        const form = h.makeElement('form', { method: 'post' });
        const input = h.makeElement('input', { type: 'text', name: 'title', value: 'Initial', form });
        const btn = h.makeElement('button', { attrs: { type: 'submit' }, form });
        const link = h.makeElement('a', { href: '/dashboard' });
        form.appendChild(input);
        form.appendChild(btn);
        h.addToDom(form);
        h.addToDom(link);

        vm.runInNewContext(unsavedCode, h.sandbox);

        // User edits field
        h.dispatchDoc('pointerdown', { target: input, isTrusted: true });
        input.value = 'Edited Title';
        h.dispatchDoc('input', { target: input, isTrusted: true });
        assert.strictEqual(h.sandbox.eventyayUnsavedChanges.hasUnsavedChanges(), true);

        // Cancel leaving -> stays on page and preserves edit
        h.setNextConfirm(false);
        assert.strictEqual(clickLink(h, link), true);
        await Promise.resolve();
        assert.strictEqual(h.getDialogCalls().length, 1);
        assert.strictEqual(h.getDialogCalls()[0].confirmLabel, 'Leave page');
        assert.strictEqual(h.getDialogCalls()[0].cancelLabel, 'Stay on page');
        assert.strictEqual(h.getNavigatedTo(), null);
        assert.strictEqual(input.value, 'Edited Title');

        // Restore original value -> clean again
        input.value = 'Initial';
        h.dispatchDoc('input', { target: input, isTrusted: true });
        assert.strictEqual(h.sandbox.eventyayUnsavedChanges.hasUnsavedChanges(), false);
        assert.strictEqual(clickLink(h, link), false);

        // Edit again and confirm leaving -> navigates
        input.value = 'Edited Again';
        h.dispatchDoc('input', { target: input, isTrusted: true });
        h.resetNav();
        h.setNextConfirm(true);
        assert.strictEqual(clickLink(h, link), true);
        await new Promise((r) => setImmediate(r));
        assert.strictEqual(h.getNavigatedTo(), 'https://testserver/dashboard');
    }

    // 3. Anonymize page: download form + dirty confirmation form preserves unrelated values without prompt.
    {
        const h = createHarness();
        const exportForm = h.makeElement('form', {
            method: 'post',
            attrs: { 'data-asynctask': '', 'data-asynctask-download': '' },
        });
        const exportCb = h.makeElement('input', {
            type: 'checkbox', name: 'categories', value: 'orders', checked: true, form: exportForm,
        });
        const exportBtn = h.makeElement('button', { attrs: { type: 'submit' }, form: exportForm });
        exportForm.appendChild(exportCb);
        exportForm.appendChild(exportBtn);

        const anonForm = h.makeElement('form', { method: 'post' });
        const confirmCb = h.makeElement('input', {
            type: 'checkbox', name: 'invoices_downloaded', checked: false, form: anonForm,
        });
        const nameInput = h.makeElement('input', { type: 'text', name: 'name', value: '', form: anonForm });
        const anonBtn = h.makeElement('button', { attrs: { type: 'submit' }, form: anonForm });
        anonForm.appendChild(confirmCb);
        anonForm.appendChild(nameInput);
        anonForm.appendChild(anonBtn);

        h.addToDom(exportForm);
        h.addToDom(anonForm);
        vm.runInNewContext(unsavedCode, h.sandbox);

        // User edits anonymize confirmation form and also toggles export categories
        h.dispatchDoc('pointerdown', { target: confirmCb, isTrusted: true });
        confirmCb.checked = true;
        h.dispatchDoc('change', { target: confirmCb, isTrusted: true });
        h.dispatchDoc('pointerdown', { target: nameInput, isTrusted: true });
        nameInput.value = 'My Event';
        h.dispatchDoc('input', { target: nameInput, isTrusted: true });

        // Export form itself is never considered dirty
        assert.strictEqual(h.sandbox.eventyayUnsavedChanges.isFormDirty(exportForm), false);
        // Unrelated anonymize form keeps its user input
        assert.strictEqual(confirmCb.checked, true);
        assert.strictEqual(nameInput.value, 'My Event');
        // Clicking download submit button is never intercepted
        assert.strictEqual(clickLink(h, exportBtn), false);
    }

    // 4. Excluded forms: GET filter, Talks export (#unified-export), bulk selection, data-confirm.
    {
        const h = createHarness();
        const getForm = h.makeElement('form', { method: 'get', classes: ['filter-form'] });
        const getSearch = h.makeElement('input', { type: 'text', name: 'q', value: '', form: getForm });
        const getBtn = h.makeElement('button', { attrs: { type: 'submit' }, form: getForm });
        getForm.appendChild(getSearch);
        getForm.appendChild(getBtn);

        const talksExportForm = h.makeElement('form', { method: 'post' });
        const hiddenAction = h.makeElement('input', {
            type: 'hidden', name: 'action', value: 'export', form: talksExportForm,
        });
        const exportField = h.makeElement('input', {
            type: 'checkbox', name: 'export_fields', checked: false, form: talksExportForm,
        });
        const talksExportBtn = h.makeElement('button', { attrs: { type: 'submit' }, form: talksExportForm });
        talksExportForm.appendChild(hiddenAction);
        talksExportForm.appendChild(exportField);
        talksExportForm.appendChild(talksExportBtn);

        const bulkForm = h.makeElement('form', { method: 'post' });
        const rowCb = h.makeElement('input', { type: 'checkbox', name: 'voucher', checked: false, form: bulkForm });
        const batchDiv = h.makeElement('div', { classes: ['batch-select-actions'] });
        const bulkBtn = h.makeElement('button', { attrs: { type: 'submit' }, form: bulkForm });
        bulkForm.appendChild(rowCb);
        bulkForm.appendChild(batchDiv);
        bulkForm.appendChild(bulkBtn);

        const confirmForm = h.makeElement('form', { method: 'post', attrs: { 'data-confirm': 'Revoke?' } });
        const confirmInput = h.makeElement('input', {
            type: 'checkbox', name: 'ack', checked: false, form: confirmForm,
        });
        const confirmSubmit = h.makeElement('button', { attrs: { type: 'submit' }, form: confirmForm });
        confirmForm.appendChild(confirmInput);
        confirmForm.appendChild(confirmSubmit);

        h.addToDom(getForm);
        h.addToDom(talksExportForm);
        h.addToDom(bulkForm);
        h.addToDom(confirmForm);
        vm.runInNewContext(unsavedCode, h.sandbox);

        for (const el of [getSearch, exportField, rowCb, confirmInput]) {
            h.dispatchDoc('pointerdown', { target: el, isTrusted: true });
            el.checked = true;
            el.value = 'changed';
            h.dispatchDoc('change', { target: el, isTrusted: true });
        }
        assert.strictEqual(h.sandbox.eventyayUnsavedChanges.hasUnsavedChanges(), false);
    }

    // 5. Ignored links (#hash, _blank, download, tab, danger-zone-tab) never prompt.
    {
        const h = createHarness();
        const form = h.makeElement('form', { method: 'post' });
        const input = h.makeElement('input', { type: 'text', name: 'x', value: 'a', form });
        const btn = h.makeElement('button', { attrs: { type: 'submit' }, form });
        form.appendChild(input);
        form.appendChild(btn);
        h.addToDom(form);

        const hashLink = h.makeElement('a', { href: '#section' });
        const blankLink = h.makeElement('a', { href: '/help', attrs: { target: '_blank' } });
        const dlLink = h.makeElement('a', { href: '/file.zip', attrs: { download: '' } });
        const tabLink = h.makeElement('a', { href: '/tab2', attrs: { 'data-toggle': 'tab' } });
        const dangerTab = h.makeElement('div', { id: 'danger-zone-tab' });
        const dangerLink = h.makeElement('a', { href: '/anonymize' });
        dangerTab.appendChild(dangerLink);
        h.addToDom(hashLink);
        h.addToDom(blankLink);
        h.addToDom(dlLink);
        h.addToDom(tabLink);
        h.addToDom(dangerTab);

        vm.runInNewContext(unsavedCode, h.sandbox);
        vm.runInNewContext(dangerCode, h.sandbox);

        h.dispatchDoc('pointerdown', { target: input, isTrusted: true });
        input.value = 'b';
        h.dispatchDoc('input', { target: input, isTrusted: true });
        assert.strictEqual(h.sandbox.eventyayUnsavedChanges.hasUnsavedChanges(), true);

        for (const l of [hashLink, blankLink, dlLink, tabLink, dangerLink]) {
            assert.strictEqual(clickLink(h, l), false);
        }
        assert.strictEqual(h.getDialogCalls().length, 0);
    }

    // 6. Custom provider registration (PDF editor) + fallback dialog when #pretix-confirm-dialog absent.
    {
        const h = createHarness();
        // Remove #pretix-confirm-dialog to exercise fallback <dialog>
        h.confirmDialogEl.id = 'removed';
        const link = h.makeElement('a', { href: '/orders' });
        h.addToDom(link);
        vm.runInNewContext(unsavedCode, h.sandbox);

        let editorDirty = true;
        h.sandbox.eventyayUnsavedChanges.register(
            'pdf-editor',
            () => editorDirty,
            'Leave editor?',
            () => { editorDirty = false; }
        );
        assert.strictEqual(h.sandbox.eventyayUnsavedChanges.hasUnsavedChanges(), true);

        // Fallback dialog should be created in DOM when link is clicked
        let showModalCalled = false;
        const origCreate = h.sandbox.document.createElement;
        h.sandbox.document.createElement = (tag) => {
            const created = origCreate(tag);
            if (tag.toLowerCase() === 'dialog') {
                created.showModal = () => { showModalCalled = true; created.open = true; };
                created.close = () => { created.open = false; };
            }
            return created;
        };
        assert.strictEqual(clickLink(h, link), true);
        assert.strictEqual(showModalCalled, true);
        const confirmBtn = h.sandbox.document.getElementById('eventyay-unsaved-confirm-dialog-confirm');
        confirmBtn._listeners.click[0]();
        await new Promise((r) => setImmediate(r));
        assert.strictEqual(editorDirty, false);
        assert.strictEqual(h.getNavigatedTo(), 'https://testserver/orders');
    }

    // 7. showOrgaConfirmDialog supports options object (title, custom labels).
    {
        const ids = {};
        const makeNode = (id) => ({
            id,
            textContent: '',
            className: '',
            open: false,
            showModal() { this.open = true; },
            close() { this.open = false; },
            focus() {},
            _l: {},
            addEventListener(t, cb) { (this._l[t] = this._l[t] || []).push(cb); },
            removeEventListener() {},
        });
        for (const id of [
            'orga-confirm-dialog',
            'orga-confirm-dialog-title',
            'orga-confirm-dialog-message',
            'orga-confirm-dialog-confirm',
            'orga-confirm-dialog-cancel',
        ]) {
            ids[id] = makeNode(id);
        }
        const ctx = {
            onReady: () => {},
            gettext: (s) => s,
            document: {
                getElementById: (id) => ids[id] || null,
                addEventListener: () => {},
                querySelectorAll: () => [],
            },
            window: {},
        };
        ctx.window = ctx;
        vm.runInNewContext(orgaMainCode, ctx);
        const p = ctx.window.showOrgaConfirmDialog({
            title: 'Unsaved changes',
            message: 'Discard edits?',
            confirmLabel: 'Leave page',
            cancelLabel: 'Stay on page',
            confirmClass: 'btn-danger',
        });
        assert.strictEqual(ids['orga-confirm-dialog-title'].textContent, 'Unsaved changes');
        assert.strictEqual(ids['orga-confirm-dialog-message'].textContent, 'Discard edits?');
        assert.strictEqual(ids['orga-confirm-dialog-confirm'].textContent, 'Leave page');
        assert.strictEqual(ids['orga-confirm-dialog-cancel'].textContent, 'Stay on page');
        assert.strictEqual(ids['orga-confirm-dialog-confirm'].className, 'btn btn-danger');
        ids['orga-confirm-dialog-confirm']._l.click[0]();
        assert.strictEqual(await p, true);
    }
}

runTests().catch((err) => {
    console.error(err);
    process.exit(1);
});
"""
    subprocess.run(
        [node, '-e', node_script, str(unsaved_js), str(danger_js), str(orga_main_js)],
        check=True,
        capture_output=True,
        text=True,
    )


@pytest.mark.django_db
def test_control_common_orga_cfp_templates_use_centralized_unsaved_guard(organizer_client, organizer, event, settings):
    settings.SITE_URL = 'https://testserver'

    # 1. eventyay_common: event settings + organizer teams
    settings_url = reverse('eventyay_common:event.update', kwargs={'organizer': organizer.slug, 'event': event.slug})
    teams_url = reverse('eventyay_common:organizer.teams', kwargs={'organizer': organizer.slug})
    for url in (settings_url, teams_url):
        resp = organizer_client.get(url)
        assert resp.status_code == 200
        html = resp.content.decode()
        assert 'common/js/unsavedChanges.js' in html
        assert 'pretixcontrol/js/ui/confirmDialog.js' in html
        assert 'id="pretix-confirm-dialog"' in html
        assert 'are-you-sure' not in html

    # Saving team permissions succeeds without interference
    with scope(organizer=organizer):
        team = organizer.teams.create(name='Reviewers', can_view_orders=False)
    save_resp = organizer_client.post(
        teams_url,
        {
            'team_action': 'update',
            'team_id': str(team.pk),
            f'team-{team.pk}-name': 'Reviewers',
            f'team-{team.pk}-all_events': 'on',
            f'team-{team.pk}-can_view_orders': 'on',
        },
        follow=True,
    )
    assert save_resp.status_code == 200
    with scope(organizer=organizer):
        team.refresh_from_db()
        assert team.can_view_orders is True

    # 2. pretixcontrol: PDF editor + anonymize page
    with scope(organizer=organizer):
        layout = BadgeLayout.objects.create(event=event, name='Badge', default=True)
    pdf_url = reverse(
        'plugins:badges:edit',
        kwargs={'organizer': organizer.slug, 'event': event.slug, 'layout': layout.pk},
    )
    # Enable badges plugin for the event
    plugins = [p for p in event.get_plugins() if p]
    if 'eventyay.plugins.badges' not in plugins:
        plugins.append('eventyay.plugins.badges')
        event.plugins = ','.join(plugins)
        event.save(update_fields=['plugins'])

    pdf_resp = organizer_client.get(pdf_url)
    assert pdf_resp.status_code == 200
    pdf_html = pdf_resp.content.decode()
    assert 'common/js/unsavedChanges.js' in pdf_html
    assert 'pretixcontrol/js/ui/confirmDialog.js' in pdf_html
    assert 'are-you-sure' not in pdf_html

    # 3. orga: import/export page
    orga_export_url = reverse('orga:settings.import_export', kwargs={'organizer': organizer.slug, 'event': event.slug})
    orga_resp = organizer_client.get(orga_export_url)
    assert orga_resp.status_code == 200
    orga_html = orga_resp.content.decode()
    assert 'common/js/unsavedChanges.js' in orga_html
    assert 'id="orga-confirm-dialog"' in orga_html
    assert 'are-you-sure' not in orga_html


@pytest.mark.django_db
def test_anonymize_page_loads_centralized_guard_and_preserves_input_on_failed_save(client, organizer, event, settings):
    settings.SITE_URL = 'https://testserver'
    user = User.objects.create_user('core-owner@example.com', 'secret')
    create_core_team(organizer, user)
    event.date_from = event.date_to = now() - timedelta(days=30)
    event.live = False
    event.save()

    client.force_login(user)
    session = client.session
    session['eventyay_auth_login_time'] = 9999999999
    session.save()

    anonymize_url = reverse('control:event.anonymize', kwargs={'organizer': organizer.slug, 'event': event.slug})
    page = client.get(anonymize_url)
    assert page.status_code == 200
    html = page.content.decode()
    assert 'common/js/unsavedChanges.js' in html
    assert 'data-asynctask-download' in html
    assert 'are-you-sure' not in html

    # Failed validation on anonymize form preserves submitted input
    failed = client.post(anonymize_url, {'invoices_downloaded': 'on', 'name': 'wrong event name'})
    assert failed.status_code == 200
    failed_html = failed.content.decode()
    assert 'wrong event name' in failed_html
    assert 'checked' in failed_html
