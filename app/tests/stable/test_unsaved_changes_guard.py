import shutil
import subprocess
import time
from datetime import timedelta
from pathlib import Path

import pytest
from compressor.offline.django import DjangoParser
from django.conf import settings
from django.template import Context
from django.test import override_settings
from django.urls import reverse
from django.utils.timezone import now
from django_scopes import scope, scopes_disabled

from eventyay.base.models import Order, Team, User
from eventyay.base.models.auth import StaffSession
from eventyay.base.services.organizer_creation import create_core_team


REPO_APP_DIR = Path(__file__).resolve().parents[2]


def _open_session(client, user):
    client.force_login(user)
    session = client.session
    session['eventyay_auth_login_time'] = int(time.time())
    session.save()


@pytest.fixture(autouse=True)
def _site_url(settings):
    settings.SITE_URL = 'https://testserver'


@pytest.fixture
def owner(organizer):
    user = User.objects.create_user('owner-8512@example.com', 'owner')
    create_core_team(organizer, user)
    return user


@pytest.fixture
def ended_event(event):
    event.date_from = event.date_to = now() - timedelta(days=30)
    event.live = False
    event.save()
    return event


@pytest.mark.django_db
@override_settings(COMPRESS_ENABLED=False, COMPRESS_OFFLINE=False)
def test_templates_load_unsaved_changes_guard_and_drop_are_you_sure(client, owner, organizer, ended_event):
    templates = (
        'pretixcontrol/base.html',
        'eventyay_common/base.html',
        'orga/base.html',
        'pretixcontrol/admin/pages/base.html',
        'cfp/includes/forms_header.html',
    )
    parser = DjangoParser(charset='utf-8')
    context = Context(parser.get_init_context(getattr(settings, 'COMPRESS_OFFLINE_CONTEXT', {})))
    for template_name in templates:
        template = parser.parse(template_name)
        compress_nodes = [
            node for node in parser.walk_nodes(template, context=context) if node.__class__.__name__ == 'CompressorNode'
        ]
        rendered_blocks = '\n'.join(node.nodelist.render(context) for node in compress_nodes)
        assert 'common/js/unsavedChanges.js' in rendered_blocks, template_name
        assert 'jquery.are-you-sure.js' not in rendered_blocks, template_name
        if template_name == 'pretixcontrol/base.html':
            assert 'pretixcontrol/js/ui/confirmDialog.js' in rendered_blocks

    _open_session(client, owner)
    urls = [
        reverse('control:event.orders', kwargs={'organizer': organizer.slug, 'event': ended_event.slug}),
        reverse('control:event.anonymize', kwargs={'organizer': organizer.slug, 'event': ended_event.slug}),
        reverse('eventyay_common:organizer.teams', kwargs={'organizer': organizer.slug}) + '?section=permissions',
        reverse('eventyay_common:event.update', kwargs={'organizer': organizer.slug, 'event': ended_event.slug}),
        reverse('orga:event.dashboard', kwargs={'organizer': organizer.slug, 'event': ended_event.slug}),
    ]
    for url in urls:
        response = client.get(url)
        assert response.status_code == 200
        content = response.content.decode()
        assert 'jquery.are-you-sure.js' not in content
        assert 'danger-zone-navigation.js' not in content


@pytest.mark.django_db
def test_global_settings_marks_test_email_form_ignored(client):
    staff = User.objects.create_user('staff-8512@example.com', 'staff', is_staff=True)
    _open_session(client, staff)
    StaffSession.objects.create(user=staff, session_key=client.session.session_key)

    response = client.get(reverse('eventyay_admin:admin.global.settings'))
    assert response.status_code == 200
    content = response.content.decode()
    assert 'ays-ignore' not in content
    assert 'data-ays-ignore' not in content
    assert 'id="admin-test-email-form"' in content
    assert 'data-unsaved-ignore' in content


@pytest.mark.django_db
def test_anonymize_download_with_confirmation_form_on_page(client, owner, organizer, ended_event):
    with scope(event=ended_event, organizer=organizer):
        Order.objects.create(event=ended_event, code='ANON1', email='buyer@example.com', total=0, expires=now())

    _open_session(client, owner)
    page = client.get(
        reverse('control:event.anonymize', kwargs={'organizer': organizer.slug, 'event': ended_event.slug})
    )
    assert page.status_code == 200
    html = page.content.decode()
    assert 'data-asynctask' in html
    assert 'data-asynctask-download' in html

    export_url = reverse(
        'control:event.anonymize.export',
        kwargs={'organizer': organizer.slug, 'event': ended_event.slug},
    )
    export_resp = client.post(export_url, {'categories': ['contacts'], 'ajax': '1'})
    assert export_resp.status_code == 200
    data = export_resp.json()
    assert data['success'] is True, data
    assert data['redirect']


@pytest.mark.django_db
def test_team_permissions_save_works_without_legacy_are_you_sure(client, owner, organizer):
    _open_session(client, owner)
    with scopes_disabled():
        team = Team.objects.create(organizer=organizer, name='Operators', all_events=True)

    teams_base = reverse('eventyay_common:organizer.teams', kwargs={'organizer': organizer.slug})
    teams_url = f'{teams_base}?section=permissions'
    page = client.get(teams_url)
    assert page.status_code == 200
    assert 'team-permissions-form' in page.content.decode()

    prefix = f'team-{team.pk}'
    post_resp = client.post(
        teams_url,
        {
            'team_action': 'update',
            'team_id': str(team.pk),
            f'{prefix}-name': 'Operators Updated',
            f'{prefix}-all_events': 'on',
            f'{prefix}-can_change_orders': 'on',
        },
    )
    assert post_resp.status_code == 302
    team.refresh_from_db()
    assert team.name == 'Operators Updated'
    assert team.can_change_orders is True


@pytest.mark.django_db
def test_destructive_confirm_dialogs_remain_rendered_in_templates(client, owner, organizer, ended_event):
    _open_session(client, owner)
    control_page = client.get(
        reverse('control:event.orders', kwargs={'organizer': organizer.slug, 'event': ended_event.slug})
    )
    assert control_page.status_code == 200
    assert 'id="pretix-confirm-dialog"' in control_page.content.decode()

    orga_page = client.get(
        reverse('orga:event.dashboard', kwargs={'organizer': organizer.slug, 'event': ended_event.slug})
    )
    assert orga_page.status_code == 200
    assert 'id="orga-confirm-dialog"' in orga_page.content.decode()


def test_unsaved_changes_js_flows_and_async_isolation():
    node = shutil.which('node')
    assert node, 'Node.js is required to verify unsavedChanges.js behavior.'

    node_script = r"""
import assert from 'node:assert/strict';
import fs from 'node:fs';
import { pathToFileURL } from 'node:url';
import vm from 'node:vm';

const [unsavedPath, asynctaskPath, mainPath] = process.argv.slice(1);

const docListeners = {};
const winListeners = {};
const navigations = [];
let jqReadyCallbacks = [];
const jqBodyHandlers = [];
let lastAjaxOpts = null;

class FakeEl {
    constructor(tag, attrs = {}) {
        this.tagName = tag.toUpperCase();
        this.nodeType = 1;
        this.attrs = { ...attrs };
        this.name = attrs.name || '';
        this.id = attrs.id || '';
        this.type = attrs.type || '';
        this.value = attrs.value ?? '';
        this.checked = Boolean(attrs.checked);
        this.multiple = Boolean(attrs.multiple);
        this.options = attrs.options || [];
        this.files = attrs.files || [];
        this.href = attrs.href || '';
        this.parentElement = null;
        this.elements = [];
        this.classList = {
            _set: new Set(),
            add(c) { this._set.add(c); },
            remove(c) { this._set.delete(c); },
            toggle(c, force) {
                const on = force === undefined ? !this._set.has(c) : Boolean(force);
                if (on) this._set.add(c);
                else this._set.delete(c);
            },
            contains(c) { return this._set.has(c); },
        };
    }
    hasAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k); }
    getAttribute(k) { return this.hasAttribute(k) ? String(this.attrs[k]) : null; }
    setAttribute(k, v) { this.attrs[k] = String(v); }
    appendChild(child) {
        child.parentElement = this;
        if (this.tagName === 'FORM' && child.tagName !== 'BUTTON') {
            this.elements.push(child);
        }
        return child;
    }
    append(...children) { children.forEach((c) => this.appendChild(c)); }
    closest(sel) {
        let cur = this;
        while (cur) {
            if (sel === 'form' && cur.tagName === 'FORM') return cur;
            if (sel === '[data-unsaved-ignore]' && cur.hasAttribute('data-unsaved-ignore')) return cur;
            if (sel === 'a[href]' && cur.tagName === 'A' && cur.hasAttribute('href')) return cur;
            if (sel === 'label[for]' && cur.tagName === 'LABEL' && cur.hasAttribute('for')) return cur;
            cur = cur.parentElement;
        }
        return null;
    }
}

const confirmForm = new FakeEl('form', { method: 'post', id: 'anonymize-confirm-form' });
const confirmCheckbox = new FakeEl('input', { type: 'checkbox', name: 'invoices_downloaded', value: 'on' });
confirmCheckbox.form = confirmForm;
confirmForm.appendChild(confirmCheckbox);

const downloadForm = new FakeEl('form', {
    method: 'post',
    id: 'anonymize-download-form',
    action: '/export',
    'data-asynctask': '',
    'data-asynctask-download': '',
});
const csrfInput = new FakeEl('input', {
    type: 'hidden',
    name: 'csrfmiddlewaretoken',
    value: 'tok',
    form: downloadForm,
});
downloadForm.elements.push(csrfInput);

const teamForm = new FakeEl('form', {
    method: 'post',
    id: 'team-permissions-form',
    class: 'team-permissions-form',
});
const teamNameInput = new FakeEl('input', { type: 'text', name: 'name', value: 'Operators' });
teamNameInput.form = teamForm;
const permCheckbox = new FakeEl('input', { type: 'checkbox', name: 'can_change_orders', value: 'on' });
permCheckbox.form = teamForm;
teamForm.appendChild(teamNameInput);
teamForm.appendChild(permCheckbox);

const bulkForm = new FakeEl('form', {
    method: 'post',
    id: 'voucher-bulk-form',
    action: '/vouchers/bulk/',
    'data-asynctask': '',
});
const bulkCodes = new FakeEl('textarea', { name: 'codes', value: '' });
bulkCodes.form = bulkForm;
bulkForm.appendChild(bulkCodes);

const allForms = [confirmForm, downloadForm, teamForm, bulkForm];
const modalCalls = [];
let nextModalResult = true;

globalThis.window = {
    location: {
        href: 'http://testserver/control/event/org/evt/anonymize/',
        assign(url) { navigations.push(url); },
    },
    addEventListener(t, fn) { (winListeners[t] = winListeners[t] || []).push(fn); },
    removeEventListener() {},
    setTimeout,
    clearTimeout,
    showConfirmDialog(opts) {
        modalCalls.push(opts);
        return Promise.resolve(nextModalResult);
    },
};

globalThis.document = {
    readyState: 'complete',
    body: null,
    addEventListener(t, fn) { (docListeners[t] = docListeners[t] || []).push(fn); },
    removeEventListener() {},
    querySelectorAll(sel) { return sel === 'form' ? allForms : []; },
    querySelector() { return null; },
    getElementById() { return null; },
};

globalThis.gettext = (s) => s;
globalThis.history = { replaceState() {}, pushState() {} };

const makeJq = (sel) => {
    if (typeof sel === 'function') {
        jqReadyCallbacks.push(sel);
        return {};
    }
    const el = sel && sel.tagName ? sel : { tagName: 'DIV' };
    return {
        length: 1,
        0: el,
        is: (q) => q.startsWith('[') && el.hasAttribute && el.hasAttribute(q.slice(1, -1)),
        attr: (k) => (el.getAttribute ? el.getAttribute(k) : ''),
        data: () => false,
        find: () => makeJq(null),
        filter: () => makeJq(null),
        fadeOut: () => {},
        on(evt, selector, fn) {
            if (typeof selector === 'string' && typeof fn === 'function') {
                jqBodyHandlers.push({ evt, selector, fn });
            }
            return this;
        },
        text: () => makeJq(null),
        html: () => makeJq(null),
        show: () => makeJq(null),
        hide: () => makeJq(null),
        addClass: () => makeJq(null),
        removeClass: () => makeJq(null),
        serialize: () => 'csrfmiddlewaretoken=tok',
    };
};
makeJq.ajax = (opts) => { lastAjaxOpts = opts; };
globalThis.$ = makeJq;
globalThis.jQuery = makeJq;
globalThis.location = globalThis.window.location;

// Run classic asynctask.js BEFORE deferred ES module unsavedChanges.js loads.
vm.runInThisContext(fs.readFileSync(asynctaskPath, 'utf8'), { filename: asynctaskPath });
jqReadyCallbacks.forEach((cb) => cb());
jqReadyCallbacks = [];

// Verify main.js does not register beforeunload or require $.fn.areYouSure.
const mainCode = fs.readFileSync(mainPath, 'utf8');
assert.ok(!mainCode.includes('areYouSure'), 'main.js must not invoke areYouSure');
assert.equal((winListeners.beforeunload || []).length, 0, 'no native beforeunload listener registered');

const mod = await import(pathToFileURL(unsavedPath).href);

const dispatch = (type, payload) => {
    const evt = {
        defaultPrevented: false,
        preventDefault() { this.defaultPrevented = true; },
        ...payload,
    };
    (docListeners[type] || []).forEach((fn) => fn(evt));
    return evt;
};

// 1. Unmodified navigation does not warn.
const navLink = new FakeEl('a', { href: 'http://testserver/control/event/org/evt/settings/' });
const cleanClick = dispatch('click', { button: 0, target: navLink });
assert.equal(cleanClick.defaultPrevented, false);
assert.equal(modalCalls.length, 0);

// 2. Anonymize confirmation checked + Download selected data via asynctask.js:
//    does not prompt, preserves confirmation state, keeps other dirty forms intact.
dispatch('pointerdown', { target: confirmCheckbox });
confirmCheckbox.checked = true;
dispatch('change', { target: confirmCheckbox, isTrusted: false });
assert.equal(mod.isDirty(confirmForm), true);

const asyncSubmitHandler = jqBodyHandlers.find((h) => h.selector === 'form[data-asynctask]');
assert.ok(asyncSubmitHandler);
asyncSubmitHandler.fn.call(downloadForm, { preventDefault() {} });
assert.ok(lastAjaxOpts, 'asynctask submitted via ajax');
lastAjaxOpts.success.call(downloadForm, { redirect: 'http://testserver/download/123', success: true });
assert.equal(confirmCheckbox.checked, true, 'checkbox state preserved after async download');
assert.equal(mod.isDirty(confirmForm), true, 'async download only cleans submitted form, not confirmForm');
assert.equal(mod.isDirty(downloadForm), false, 'download form stays clean');
assert.equal(modalCalls.length, 0, 'async download did not trigger unsaved-changes dialog');

// Clean up confirmForm by restoring checkbox (edit-then-restore returns clean).
confirmCheckbox.checked = false;
dispatch('change', { target: confirmCheckbox });
assert.equal(mod.isDirty(confirmForm), false, 'edit-then-restore clears dirty state');

// 3. Team permissions: edit -> navigation prompt cancel stays, confirm leaves; save clears only teamForm.
dispatch('focusin', { target: permCheckbox });
permCheckbox.checked = true;
dispatch('change', { target: permCheckbox, isTrusted: false });
assert.equal(mod.isDirty(teamForm), true);

nextModalResult = false;
const blockedClick = dispatch('click', { button: 0, target: navLink });
await new Promise((resolve) => setTimeout(resolve, 0));
assert.equal(blockedClick.defaultPrevented, true);
assert.equal(modalCalls.length, 1);
assert.equal(navigations.length, 0, 'cancelling modal stays on page');

nextModalResult = true;
const confirmedClick = dispatch('click', { button: 0, target: navLink });
await new Promise((resolve) => setTimeout(resolve, 0));
assert.equal(confirmedClick.defaultPrevented, true);
assert.deepEqual(navigations, ['http://testserver/control/event/org/evt/settings/']);

teamForm.requestSubmit = () => {
    dispatch('submit', { target: teamForm });
};
// Validation-failed submit preserves dirty state; another dirty form guards submit until confirmed.
dispatch('focusin', { target: confirmCheckbox });
confirmCheckbox.checked = true;
dispatch('change', { target: confirmCheckbox });

const invalidSubmit = dispatch('submit', { target: teamForm, defaultPrevented: true });
assert.equal(invalidSubmit.defaultPrevented, true);
assert.equal(mod.isDirty(teamForm), true, 'prevented save preserves dirty state');

nextModalResult = false;
const guardedSubmit = dispatch('submit', { target: teamForm });
await new Promise((resolve) => setTimeout(resolve, 0));
assert.equal(guardedSubmit.defaultPrevented, true, 'dirty other form guards navigation submit');
assert.equal(mod.isDirty(teamForm), true, 'cancelling guarded submit preserves teamForm dirty state');

nextModalResult = true;
const confirmedSubmit = dispatch('submit', { target: teamForm });
await new Promise((resolve) => setTimeout(resolve, 0));
assert.equal(confirmedSubmit.defaultPrevented, true);
assert.equal(mod.isDirty(teamForm), false, 'confirming guarded submit clears submitted form');
assert.equal(mod.isDirty(confirmForm), true, 'saving teamForm does not clear confirmForm');

// Current-URL links are guarded when dirty; fragment-only links remain exempt.
const currentUrlLink = new FakeEl('a', { href: 'http://testserver/control/event/org/evt/anonymize/' });
nextModalResult = false;
const currentUrlClick = dispatch('click', { button: 0, target: currentUrlLink });
await new Promise((resolve) => setTimeout(resolve, 0));
assert.equal(currentUrlClick.defaultPrevented, true, 'link to current URL must be guarded when dirty');

const fragmentLink = new FakeEl('a', { href: '#danger-zone-tab' });
const fragmentClick = dispatch('click', { button: 0, target: fragmentLink });
assert.equal(fragmentClick.defaultPrevented, false, 'fragment-only link stays exempt');

// Persistent form[data-asynctask] (non-download) is tracked, cleared on success,
// and guards non-download async redirect when another form is dirty.
dispatch('focusin', { target: bulkCodes });
bulkCodes.value = 'CODE-1';
dispatch('input', { target: bulkCodes });
assert.equal(mod.isDirty(bulkForm), true, 'persistent async form is tracked');

lastAjaxOpts = null;
asyncSubmitHandler.fn.call(bulkForm, { preventDefault() {} });
nextModalResult = false;
const blockedRedirect = 'http://testserver/control/event/org/evt/vouchers/';
lastAjaxOpts.success.call(bulkForm, { redirect: blockedRedirect, success: true });
await new Promise((resolve) => setTimeout(resolve, 0));
assert.equal(mod.isDirty(bulkForm), false, 'async success clears submitted async form');
assert.notEqual(globalThis.window.location.href, blockedRedirect, 'async redirect blocked when confirmForm dirty');

nextModalResult = true;
lastAjaxOpts.success.call(bulkForm, { redirect: blockedRedirect, success: true });
await new Promise((resolve) => setTimeout(resolve, 0));
assert.equal(globalThis.window.location.href, blockedRedirect, 'confirming async redirect navigates');
"""
    result = subprocess.run(
        [
            node,
            '--input-type=module',
            '-e',
            node_script,
            str(REPO_APP_DIR / 'eventyay/static/common/js/unsavedChanges.js'),
            str(REPO_APP_DIR / 'eventyay/static/pretixbase/js/asynctask.js'),
            str(REPO_APP_DIR / 'eventyay/static/pretixcontrol/js/ui/main.js'),
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, f'{result.stdout}\n{result.stderr}'


def test_preview_target_and_ajax_filter_default_prevented_in_node():
    node = shutil.which('node')
    assert node, 'Node.js is required to verify preview target and ajax-filter behavior.'

    node_script = r"""
import assert from 'node:assert/strict';
import fs from 'node:fs';
import { pathToFileURL } from 'node:url';
import vm from 'node:vm';

const [unsavedPath, ajaxFilterPath] = process.argv.slice(1);

const docListeners = {};
const iframeListeners = {};
const modalResults = [];
let nextModalResult = false;
let fetchCalls = 0;

class FakeEl {
    constructor(tag, attrs = {}) {
        this.tagName = tag.toUpperCase();
        this.attrs = { ...attrs };
        this.name = attrs.name || '';
        this.id = attrs.id || '';
        this.type = attrs.type || '';
        this.value = attrs.value ?? '';
        this.href = attrs.href || '';
        this.parentElement = null;
        this.elements = [];
        this.classList = {
            contains: (c) => (this.attrs.class || '').split(/\s+/).includes(c),
            add() {},
            remove() {},
        };
    }
    hasAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k); }
    getAttribute(k) { return this.hasAttribute(k) ? String(this.attrs[k]) : null; }
    setAttribute(k, v) { this.attrs[k] = String(v); }
    addEventListener(t, fn) { (iframeListeners[t] = iframeListeners[t] || []).push(fn); }
    querySelectorAll() { return []; }
    querySelector() { return null; }
    closest(sel) {
        let cur = this;
        while (cur) {
            if (sel === 'form' && cur.tagName === 'FORM') return cur;
            if (sel === '.filter-form' && cur.classList.contains('filter-form')) return cur;
            if (sel === '[data-unsaved-ignore]' && cur.hasAttribute('data-unsaved-ignore')) return cur;
            if (sel === 'a[href]' && cur.tagName === 'A' && cur.hasAttribute('href')) return cur;
            if (sel === '.pagination-container a, .pagination a, .gc-pagination a' && cur._isPagination) return cur;
            if (sel === '.btn-clear-filter' && cur.classList.contains('btn-clear-filter')) return cur;
            cur = cur.parentElement;
        }
        return null;
    }
}

const invoiceForm = new FakeEl('form', { method: 'post', id: 'invoicing-form' });
const issuerInput = new FakeEl('input', { type: 'text', name: 'issuer', value: 'Org A' });
issuerInput.form = invoiceForm;
issuerInput.parentElement = invoiceForm;
invoiceForm.elements.push(issuerInput);

const previewBtn = new FakeEl('button', { type: 'submit', formtarget: 'preview-iframe' });
previewBtn.form = invoiceForm;
const blankSubmitter = new FakeEl('button', { type: 'submit', formtarget: '_blank' });
blankSubmitter.form = invoiceForm;

const filterForm = new FakeEl('form', { method: 'get', class: 'filter-form' });
const filterInput = new FakeEl('input', { type: 'text', name: 'q', value: '' });
filterInput.form = filterForm;
filterInput.parentElement = filterForm;
filterForm.elements.push(filterInput);

const previewIframe = new FakeEl('iframe', { id: 'preview-iframe', name: 'preview-iframe' });
previewIframe.contentDocument = { contentType: 'text/html', querySelector: () => ({}) };

const resultsRegion = new FakeEl('div', { 'data-ajax-results-region': '' });
const paginationLink = new FakeEl('a', { href: '?page=2' });
paginationLink._isPagination = true;

globalThis.window = {
    location: { href: 'http://testserver/control/event/org/evt/invoicing/' },
    addEventListener() {},
    setTimeout,
    clearTimeout,
    showConfirmDialog(opts) {
        modalResults.push(opts);
        return Promise.resolve(nextModalResult);
    },
};
globalThis.document = {
    readyState: 'complete',
    body: null,
    addEventListener(t, fn, cap) {
        docListeners[t] = docListeners[t] || [];
        docListeners[t].push({ fn, cap: Boolean(cap) });
    },
    querySelectorAll(sel) {
        if (sel === 'form') return [invoiceForm, filterForm];
        if (sel === 'iframe[name]') return [previewIframe];
        return [];
    },
    querySelector(sel) {
        if (sel === '[data-ajax-results-region]') return resultsRegion;
        return null;
    },
    getElementById: () => null,
};
globalThis.fetch = () => {
    fetchCalls += 1;
    return Promise.resolve({ ok: true, text: async () => '' });
};
globalThis.FormData = class { entries() { return [][Symbol.iterator](); } };

const mod = await import(pathToFileURL(unsavedPath).href);
vm.runInThisContext(fs.readFileSync(ajaxFilterPath, 'utf8'), { filename: ajaxFilterPath });

const dispatch = (type, payload) => {
    const evt = {
        defaultPrevented: false,
        preventDefault() { this.defaultPrevented = true; },
        ...payload,
    };
    const handlers = (docListeners[type] || []).slice().sort((a, b) => Number(b.cap) - Number(a.cap));
    handlers.forEach((entry) => entry.fn(evt));
    return evt;
};

// Dirty invoiceForm.
dispatch('focusin', { target: issuerInput });
issuerInput.value = 'Org B';
dispatch('input', { target: issuerInput });
assert.equal(mod.isDirty(invoiceForm), true);

// Non-current target (_blank) must NOT markClean on submit.
dispatch('submit', { target: invoiceForm, submitter: blankSubmitter });
assert.equal(mod.isDirty(invoiceForm), true, '_blank submit keeps form dirty');

// Preview iframe submit: stays dirty before load and when preview HTML contains errors; resets baseline on success.
dispatch('submit', { target: invoiceForm, submitter: previewBtn });
assert.equal(mod.isDirty(invoiceForm), true, 'preview submit keeps form dirty until iframe loads');
(iframeListeners.load || []).forEach((fn) => fn());
assert.equal(mod.isDirty(invoiceForm), true, 'failed preview HTML preserves dirty state');

dispatch('submit', { target: invoiceForm, submitter: previewBtn });
previewIframe.contentDocument = { contentType: 'application/pdf', querySelector: () => null };
(iframeListeners.load || []).forEach((fn) => fn());
assert.equal(mod.isDirty(invoiceForm), false, 'successful preview resets baseline clean');

// Dirty invoiceForm again and verify ajax-filter stops when unsavedChanges calls preventDefault().
issuerInput.value = 'Org C';
dispatch('input', { target: issuerInput });
assert.equal(mod.isDirty(invoiceForm), true);

nextModalResult = false;
const blockedFilterSubmit = dispatch('submit', { target: filterForm });
await new Promise((resolve) => setTimeout(resolve, 0));
assert.equal(blockedFilterSubmit.defaultPrevented, true);
assert.equal(fetchCalls, 0, 'ajax-filter submit handler stops when defaultPrevented');

const blockedPaginationClick = dispatch('click', { button: 0, target: paginationLink });
await new Promise((resolve) => setTimeout(resolve, 0));
assert.equal(blockedPaginationClick.defaultPrevented, true);
assert.equal(fetchCalls, 0, 'ajax-filter pagination handler stops when defaultPrevented');
assert.equal(modalResults.length, 2);
"""
    result = subprocess.run(
        [
            node,
            '--input-type=module',
            '-e',
            node_script,
            str(REPO_APP_DIR / 'eventyay/static/common/js/unsavedChanges.js'),
            str(REPO_APP_DIR / 'eventyay/static/eventyay-common/js/ajax-filter.js'),
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, f'{result.stdout}\n{result.stderr}'


def test_editor_js_and_confirm_dialog_and_form_tools_in_node():
    node = shutil.which('node')
    assert node, 'Node.js is required to verify editor.js, confirmDialog.js, and formTools.js behavior.'

    node_script = r"""
import assert from 'node:assert/strict';
import fs from 'node:fs';
import { pathToFileURL } from 'node:url';
import vm from 'node:vm';

const [editorPath, confirmPath, formToolsPath, unsavedPath] = process.argv.slice(1);

const docListeners = {};
const formSubmitListeners = [];
const confirmCalls = [];
const noop = () => {};

class SimpleEl {
    constructor(id, attrs = {}) {
        this.id = id;
        this.tagName = attrs.tagName || 'DIALOG';
        this.attrs = { ...attrs };
        this.dataset = { ...attrs.dataset };
        this.textContent = '';
        this.className = '';
        this.open = false;
        this._listeners = {};
    }
    hasAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k); }
    getAttribute(k) { return this.hasAttribute(k) ? String(this.attrs[k]) : null; }
    addEventListener(t, fn) { (this._listeners[t] = this._listeners[t] || []).push(fn); }
    removeEventListener(t, fn) {
        if (!this._listeners[t]) return;
        this._listeners[t] = this._listeners[t].filter((f) => f !== fn);
    }
    showModal() { this.open = true; }
    close() { this.open = false; }
    focus() {}
    click() { (this._listeners.click || []).forEach((fn) => fn({ target: this })); }
}

const dialogEl = new SimpleEl('pretix-confirm-dialog');
const titleEl = new SimpleEl('pretix-confirm-dialog-title', { tagName: 'H4' });
const messageEl = new SimpleEl('pretix-confirm-dialog-message', { tagName: 'P' });
const confirmBtn = new SimpleEl('pretix-confirm-dialog-confirm', { tagName: 'BUTTON' });
const cancelBtn = new SimpleEl('pretix-confirm-dialog-cancel', { tagName: 'BUTTON' });

const elementsById = {
    'pretix-confirm-dialog': dialogEl,
    'pretix-confirm-dialog-title': titleEl,
    'pretix-confirm-dialog-message': messageEl,
    'pretix-confirm-dialog-confirm': confirmBtn,
    'pretix-confirm-dialog-cancel': cancelBtn,
};

const winListeners = {};
const pendingPosts = [];
const makeJq = (sel) => {
    if (typeof sel === 'function') return {};
    const jq = {
        length: 1,
        val: () => '',
        data: () => jq,
        text: () => jq,
        attr: () => '',
        prop: () => jq,
        is: () => false,
        on: () => jq,
        bind: () => jq,
        click: () => jq,
        find: () => jq,
        closest: () => jq,
        parent: () => jq,
        addClass: () => jq,
        hide: () => jq,
        show: () => jq,
        html: () => jq,
        fileupload: () => jq,
        get: () => ({ tabIndex: 0 }),
    };
    return jq;
};
makeJq.trim = (s) => (s || '').trim();
makeJq.support = { fileInput: true };
makeJq.post = (_u, payload, cb) => { pendingPosts.push({ payload, cb }); return { fail: () => ({}) }; };

globalThis.$ = makeJq;
globalThis.jQuery = makeJq;
globalThis.gettext = (s) => s;
globalThis.PDFJS = {
    getDocument: () => ({ promise: { then: noop } }),
};
globalThis.alert = noop;
globalThis.fabric = {
    util: {
        createClass: (_p, def) => Object.assign(function () {}, { prototype: def }),
        object: { extend: Object.assign },
    },
    Image: noop, Rect: noop, Textbox: noop, Object: { _fromObject: noop },
    Color: function () { return { _source: [0, 0, 0, 1] }; },
};

globalThis.window = {
    location: { href: 'http://testserver/editor' },
    addEventListener(t, fn) { (winListeners[t] = winListeners[t] || []).push(fn); },
    removeEventListener() {},
    setTimeout: noop,
    setInterval: noop,
};
globalThis.location = globalThis.window.location;
globalThis.document = {
    readyState: 'complete',
    body: null,
    addEventListener(t, fn) { (docListeners[t] = docListeners[t] || []).push(fn); },
    removeEventListener() {},
    getElementById: (id) => elementsById[id] || null,
    querySelectorAll: () => [],
    querySelector: () => null,
};

// 1. Run editor.js synchronously BEFORE unsavedChanges.js loads.
vm.runInThisContext(fs.readFileSync(editorPath, 'utf8'), { filename: editorPath });
globalThis.editor.init();
assert.equal(globalThis.window.onbeforeunload, undefined, 'editor.js must not set window.onbeforeunload');

globalThis.HTMLElement = SimpleEl;
globalThis.onReady = (fn) => fn();
// 2. Run formTools.js and verify it registers zero beforeunload handlers.
vm.runInThisContext(fs.readFileSync(formToolsPath, 'utf8'), { filename: formToolsPath });
assert.equal((winListeners.beforeunload || []).length, 0, 'formTools.js must not register beforeunload');

// 3. Import deferred unsavedChanges.js and verify pre-queued editor registration drains properly.
const mod = await import(pathToFileURL(unsavedPath).href);
assert.equal(mod.isAnyDirty(), false);
globalThis.editor.dirty = true;
assert.equal(mod.isAnyDirty(), true, 'editor.dirty feeds centralized guard via pre-load queue');
globalThis.editor.dirty = false;
assert.equal(mod.isAnyDirty(), false);

// 4. Verify confirmDialog.js still intercepts destructive form[data-confirm] submissions.
vm.runInThisContext(fs.readFileSync(confirmPath, 'utf8'), { filename: confirmPath });
const destructiveForm = {
    dataset: { confirm: 'Delete everything?', confirmTitle: 'Danger' },
    matches: (sel) => sel === 'form[data-confirm]',
    requestSubmit() { formSubmitListeners.push('submitted'); },
    submit() { formSubmitListeners.push('submitted'); },
};
let prevented = false;
const submitHandlers = docListeners.submit.slice(1); // skip unsavedChanges submit handler
submitHandlers.forEach((fn) => fn({
    target: destructiveForm,
    preventDefault() { prevented = true; },
    stopPropagation() {},
}));
assert.equal(prevented, true);
assert.equal(dialogEl.open, true, 'confirmDialog opens modal for data-confirm');
cancelBtn.click();
await new Promise((resolve) => setTimeout(resolve, 0));
assert.equal(formSubmitListeners.length, 0, 'cancelling confirmDialog blocks destructive submit');

submitHandlers.forEach((fn) => fn({
    target: destructiveForm,
    preventDefault() { confirmCalls.push('prevented'); },
    stopPropagation() {},
}));
confirmBtn.click();
await new Promise((resolve) => setTimeout(resolve, 0));
assert.deepEqual(formSubmitListeners, ['submitted'], 'confirming confirmDialog submits destructive form');
"""
    result = subprocess.run(
        [
            node,
            '--input-type=module',
            '-e',
            node_script,
            str(REPO_APP_DIR / 'eventyay/static/pretixcontrol/js/ui/editor.js'),
            str(REPO_APP_DIR / 'eventyay/static/pretixcontrol/js/ui/confirmDialog.js'),
            str(REPO_APP_DIR / 'eventyay/static/common/js/formTools.js'),
            str(REPO_APP_DIR / 'eventyay/static/common/js/unsavedChanges.js'),
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, f'{result.stdout}\n{result.stderr}'
