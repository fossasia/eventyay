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
    for template_path in (
        REPO_APP_DIR / 'eventyay/common/templates/common/fragment_language_switch.html',
        REPO_APP_DIR / 'eventyay/common/templates/common/fragment_header_user.html',
    ):
        template_source = template_path.read_text(encoding='utf-8')
        assert 'action="{% url \'eventyay_common:account.locale\' %}"' in template_source
        assert 'data-unsaved-ignore' in template_source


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
        this.defaultValue = attrs.defaultValue ?? this.value;
        this.checked = Boolean(attrs.checked);
        this.defaultChecked = Object.prototype.hasOwnProperty.call(attrs, 'defaultChecked')
            ? Boolean(attrs.defaultChecked)
            : this.checked;
        this.multiple = Boolean(attrs.multiple);
        this.options = attrs.options || [];
        this.files = attrs.files || [];
        this.href = attrs.href || '';
        this.parentElement = null;
        this.elements = [];
        this.childNodes = [];
        this.body = null;
        this.dataset = {};
        this.style = {};
        this._listeners = {};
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
        this.childNodes.push(child);
        return child;
    }
    addEventListener(t, fn) { (this._listeners[t] = this._listeners[t] || []).push(fn); }
    dispatchEvent(evt) { (this._listeners[evt.type] || []).forEach((fn) => fn(evt)); return true; }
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

const autofillForm = new FakeEl('form', { method: 'post', id: 'autofill-form' });
const autofillEmail = new FakeEl('input', {
    type: 'text',
    name: 'email',
    defaultValue: 'orig@example.com',
    value: 'autofilled@example.com',
});
autofillEmail.form = autofillForm;
autofillForm.appendChild(autofillEmail);

const ordersBulkForm = new FakeEl('form', {
    method: 'post',
    id: 'orders-bulk-form',
    class: 'advanced-filter-post-form',
    'data-unsaved-ignore': '',
});
const orderRowCheckbox = new FakeEl('input', {
    type: 'checkbox',
    name: 'order',
    class: 'batch-select-checkbox',
    value: 'ORD1',
});
orderRowCheckbox.form = ordersBulkForm;
ordersBulkForm.appendChild(orderRowCheckbox);

const widgetForm = new FakeEl('form', { method: 'post', id: 'widget-form' });
const widgetSelect = new FakeEl('select', {
    name: 'role',
    options: [
        { value: 'viewer', defaultSelected: true, selected: true },
        { value: 'admin', defaultSelected: false, selected: false },
    ],
});
widgetSelect.value = 'viewer';
widgetSelect.form = widgetForm;
widgetForm.appendChild(widgetSelect);

const allForms = [confirmForm, downloadForm, teamForm, bulkForm, autofillForm, widgetForm, ordersBulkForm];
const modalCalls = [];
let nextModalResult = true;
let downloadIframeEl = null;
let downloadIframeLoads = 0;
let mainLightboxInitCalls = 0;

const pageLocation = {
    href: 'http://testserver/control/event/org/evt/anonymize/',
    assign(url) { navigations.push(url); },
    toString() { return this.href; },
};

globalThis.window = {
    location: pageLocation,
    addEventListener(t, fn) { (winListeners[t] = winListeners[t] || []).push(fn); },
    removeEventListener() {},
    setTimeout,
    clearTimeout,
    showConfirmDialog(opts) {
        modalCalls.push(opts);
        return Promise.resolve(nextModalResult);
    },
};

const makeDownloadIframe = () => ({
    id: 'async-download-iframe',
    style: {},
    contentDocument: null,
    onload: null,
    _src: '',
    set src(url) {
        this._src = url;
        downloadIframeLoads += 1;
        downloadIframeEl = this;
    },
    get src() { return this._src; },
    triggerLoad() {
        if (typeof this.onload === 'function') this.onload();
    },
});
downloadIframeEl = null;

globalThis.document = {
    readyState: 'complete',
    documentElement: { dataset: {} },
    body: {
        appendChild(child) {
            downloadIframeEl = child;
            child.attrs = child.attrs || {};
            Object.defineProperty(child, 'attrs', {
                get() { return { src: child.src }; },
            });
            return child;
        },
    },
    location: pageLocation,
    addEventListener(t, fn) { (docListeners[t] = docListeners[t] || []).push(fn); },
    removeEventListener() {},
    dispatchEvent(evt) { (docListeners[evt.type] || []).forEach((fn) => fn(evt)); return true; },
    querySelectorAll(sel) { return sel === 'form' ? allForms : []; },
    querySelector() { return null; },
    getElementById(id) { return id === 'async-download-iframe' ? downloadIframeEl : null; },
    createElement(tag) {
        if (String(tag).toLowerCase() === 'iframe') return makeDownloadIframe();
        return new FakeEl(tag);
    },
};

globalThis.gettext = (s) => s;
globalThis.ngettext = (_s, p) => p;
globalThis.history = { replaceState() {}, pushState() {} };
globalThis.lightbox = { init() { mainLightboxInitCalls += 1; } };
globalThis.moment = { locale() {} };
globalThis.questions_toggle_dependent = () => {};
globalThis.setup_collapsible_details = () => {};
globalThis.alert = () => {};

const makeJq = (sel) => {
    if (typeof sel === 'function') {
        jqReadyCallbacks.push(sel);
        return {};
    }
    if (typeof sel === 'string' && sel.startsWith('<iframe')) {
        downloadIframeEl = {
            attrs: {},
            handlers: {},
            contentDocument: null,
            off(evt) {
                delete this.handlers[evt];
                return this;
            },
            on(evt, fn) {
                (this.handlers[evt] = this.handlers[evt] || []).push(fn);
                return this;
            },
            attr(k, v) {
                if (v === undefined) return this.attrs[k];
                this.attrs[k] = v;
                if (k === 'src') downloadIframeLoads += 1;
                return this;
            },
            triggerLoad() {
                (this.handlers.load || []).forEach((fn) => fn.call(this));
            },
        };
        return Object.assign(makeJq(downloadIframeEl), {
            length: 1,
            0: downloadIframeEl,
            off: (evt) => makeJq(downloadIframeEl.off(evt)),
            on: (evt, fn) => makeJq(downloadIframeEl.on(evt, fn)),
            attr: (k, v) => {
                const res = downloadIframeEl.attr(k, v);
                return v === undefined ? res : makeJq(downloadIframeEl);
            },
        });
    }
    if (sel === '#async-download-iframe') {
        if (!downloadIframeEl) {
            return makeJqEmpty();
        }
        return makeJq(downloadIframeEl);
    }
    if (typeof sel === 'string' && sel !== 'body') {
        return makeJqEmpty();
    }
    const el = sel && (sel.tagName || sel === downloadIframeEl) ? sel : { tagName: 'DIV' };
    return {
        length: 1,
        0: el,
        is: (q) => q.startsWith('[') && el.hasAttribute && el.hasAttribute(q.slice(1, -1)),
        attr: (k, v) => {
            if (el === downloadIframeEl) return downloadIframeEl.attr(k, v);
            return el.getAttribute ? el.getAttribute(k) : '';
        },
        off: (evt) => {
            if (el === downloadIframeEl) downloadIframeEl.off(evt);
            return makeJq(el);
        },
        on(evt, selector, fn) {
            if (el === downloadIframeEl && typeof selector === 'function') {
                downloadIframeEl.on(evt, selector);
                return this;
            }
            if (typeof selector === 'string' && typeof fn === 'function') {
                jqBodyHandlers.push({ evt, selector, fn });
            }
            return this;
        },
        data: () => false,
        find: () => makeJqEmpty(),
        filter: () => makeJqEmpty(),
        fadeOut: () => {},
        append: () => makeJq(el),
        each: () => makeJq(el),
        text: () => makeJq(el),
        html: () => makeJq(el),
        show: () => makeJq(el),
        hide: () => makeJq(el),
        addClass: () => makeJq(el),
        removeClass: () => makeJq(el),
        ajaxError: () => makeJq(el),
        serialize: () => 'csrfmiddlewaretoken=tok',
    };
};
function makeJqEmpty() {
    const empty = {
        length: 0,
        is: () => false,
        attr: () => '',
        data: () => false,
        find: () => empty,
        filter: () => empty,
        first: () => empty,
        closest: () => empty,
        fadeOut: () => empty,
        on: () => empty,
        off: () => empty,
        bind: () => empty,
        click: () => empty,
        change: () => empty,
        each: () => empty,
        append: () => empty,
        appendTo: () => empty,
        text: () => empty,
        html: () => empty,
        show: () => empty,
        hide: () => empty,
        toggle: () => empty,
        addClass: () => empty,
        removeClass: () => empty,
        toggleClass: () => empty,
        prop: () => false,
        val: () => '',
        formset: () => empty,
        collapse: () => empty,
        tooltip: () => empty,
        select2: () => empty,
        colorpicker: () => empty,
        qrcode: () => empty,
    };
    return empty;
}
makeJq.ajax = (opts) => { lastAjaxOpts = opts; };
makeJq.trim = (s) => (s || '').trim();
makeJq.fn = {};
globalThis.$ = makeJq;
globalThis.jQuery = makeJq;
globalThis.location = pageLocation;

// Run classic asynctask.js and main.js BEFORE deferred ES module unsavedChanges.js loads.
vm.runInThisContext(fs.readFileSync(asynctaskPath, 'utf8'), { filename: asynctaskPath });
vm.runInThisContext(fs.readFileSync(mainPath, 'utf8'), { filename: mainPath });
jqReadyCallbacks.forEach((cb) => cb());
jqReadyCallbacks = [];

assert.equal(mainLightboxInitCalls, 1, 'main.js ready callback actually executed');
assert.equal(typeof globalThis.window.eventyayInitBatchSelection, 'function', 'main.js initialized helpers');
assert.equal(globalThis.window.onbeforeunload, undefined, 'main.js must not set window.onbeforeunload');
assert.equal((winListeners.beforeunload || []).length, 0, 'no native beforeunload listener registered');

const mod = await import(pathToFileURL(unsavedPath).href);
assert.equal(globalThis.window.onbeforeunload, undefined, 'unsavedChanges.js must not set window.onbeforeunload');
assert.equal((winListeners.beforeunload || []).length, 0, 'unsavedChanges.js must not register beforeunload');

const dispatch = (type, payload) => {
    const evt = {
        defaultPrevented: false,
        preventDefault() { this.defaultPrevented = true; },
        ...payload,
    };
    (docListeners[type] || []).forEach((fn) => fn(evt));
    return evt;
};

widgetSelect.options[0].selected = false;
widgetSelect.options[1].selected = true;
widgetSelect.value = 'admin';
dispatch('change', { target: widgetSelect, isTrusted: false });
await new Promise((resolve) => setTimeout(resolve, 0));
assert.equal(mod.isDirty(widgetForm), false, 'untrusted widget initialisation is recaptured as clean');
widgetSelect.options[1].selected = false;
widgetSelect.options[0].selected = true;
widgetSelect.value = 'viewer';
mod.resetBaseline(widgetForm);
assert.equal(mod.isDirty(widgetForm), false, 'restored widget initialisation stays clean');

// 0. After initialisation, live widget/autofill values are the baseline.
assert.equal(mod.isDirty(autofillForm), false, 'settled autofill values are the clean baseline');
autofillEmail.value = 'changed@example.com';
dispatch('input', { target: autofillEmail, isTrusted: true });
assert.equal(mod.isDirty(autofillForm), true, 'editing a settled autofill field marks dirty');
autofillEmail.value = 'autofilled@example.com';
dispatch('input', { target: autofillEmail, isTrusted: true });
assert.equal(mod.isDirty(autofillForm), false, 'restoring autofilled field returns clean');

widgetSelect.options[0].selected = false;
widgetSelect.options[1].selected = true;
widgetSelect.value = 'admin';
dispatch('change', { target: widgetSelect, isTrusted: true });
assert.equal(mod.isDirty(widgetForm), true, 'widget change without prior focusin is caught');
widgetSelect.options[1].selected = false;
widgetSelect.options[0].selected = true;
widgetSelect.value = 'viewer';
dispatch('change', { target: widgetSelect, isTrusted: true });
assert.equal(mod.isDirty(widgetForm), false, 'restoring widget selection returns clean');

const unnamedForm = new FakeEl('form', { method: 'post', id: 'mail-form' });
const unnamedSearch = new FakeEl('input', { type: 'search', id: 'placeholder-search', value: '' });
unnamedSearch.form = unnamedForm;
unnamedForm.elements.push(unnamedSearch);
allForms.push(unnamedForm);
unnamedSearch.value = 'invoice';
dispatch('input', { target: unnamedSearch, isTrusted: true });
assert.equal(mod.isDirty(unnamedForm), false, 'unnamed transient search fields are not tracked');

// Dynamically inserted form mutated via widget/autofill without prior focusin is caught on mutation.
const dynForm = new FakeEl('form', { method: 'post', id: 'dynamic-form' });
const dynInput = new FakeEl('input', { type: 'text', name: 'city', defaultValue: 'Berlin', value: 'Berlin' });
dynInput.form = dynForm;
dynForm.elements.push(dynInput);
allForms.push(dynForm);
dynInput.value = 'Munich';
dispatch('change', { target: dynInput, isTrusted: true });
assert.equal(mod.isDirty(dynForm), true, 'dynamic form mutation without focusin catches defaultValue diff');
dynInput.value = 'Berlin';
dispatch('input', { target: dynInput, isTrusted: true });
assert.equal(mod.isDirty(dynForm), false);

// GET / filter form stays untracked even after user edits.
const getFilterForm = new FakeEl('form', { method: 'get', class: 'filter-form' });
const getFilterInput = new FakeEl('input', { type: 'text', name: 'query', value: '' });
getFilterInput.form = getFilterForm;
getFilterForm.elements.push(getFilterInput);
allForms.push(getFilterForm);
dispatch('focusin', { target: getFilterInput });
getFilterInput.value = 'VIP';
dispatch('input', { target: getFilterInput });
assert.equal(mod.isDirty(getFilterForm), false, 'GET filter form stays untracked');

// 1. Unmodified navigation does not warn.
const navLink = new FakeEl('a', { href: 'http://testserver/control/event/org/evt/settings/' });
const cleanClick = dispatch('click', { button: 0, target: navLink });
assert.equal(cleanClick.defaultPrevented, false);
assert.equal(modalCalls.length, 0);

// 1b. Selecting a row in the Orders bulk-action form does not warn on navigation,
//     whereas a genuine edit on a non-bulk form still prompts.
const orderLink = new FakeEl('a', { href: 'http://testserver/control/event/org/evt/orders/ORD1/' });
dispatch('pointerdown', { target: orderRowCheckbox });
orderRowCheckbox.checked = true;
dispatch('change', { target: orderRowCheckbox, isTrusted: true });
assert.equal(mod.isDirty(ordersBulkForm), false, 'Orders bulk row selection must not mark form dirty');
const orderLinkClick = dispatch('click', { button: 0, target: orderLink });
assert.equal(orderLinkClick.defaultPrevented, false, 'navigating after Orders row selection does not prompt');
assert.equal(modalCalls.length, 0);

dispatch('focusin', { target: teamNameInput });
teamNameInput.value = 'Operators Edited';
dispatch('input', { target: teamNameInput, isTrusted: true });
assert.equal(mod.isDirty(teamForm), true, 'genuine edit on non-bulk form marks dirty');
nextModalResult = false;
const dirtyOrderClick = dispatch('click', { button: 0, target: orderLink });
await new Promise((resolve) => setTimeout(resolve, 0));
assert.equal(dirtyOrderClick.defaultPrevented, true, 'genuine edit on non-bulk form prompts on navigation');
assert.equal(modalCalls.length, 1);
modalCalls.length = 0;
teamNameInput.value = 'Operators';
dispatch('input', { target: teamNameInput, isTrusted: true });
assert.equal(mod.isDirty(teamForm), false);

// 2. Anonymize confirmation checked + Download selected data via asynctask.js:
//    uses hidden download iframe without direct navigation or prompt, keeps confirmForm dirty,
//    and confirms before navigating if the download response turns out to be an HTML page.
dispatch('pointerdown', { target: confirmCheckbox });
confirmCheckbox.checked = true;
dispatch('change', { target: confirmCheckbox, isTrusted: true });
assert.equal(mod.isDirty(confirmForm), true);

const asyncSubmitHandler = jqBodyHandlers.find((h) => h.selector === 'form[data-asynctask]');
assert.ok(asyncSubmitHandler);
const startHref = pageLocation.href;
asyncSubmitHandler.fn.call(downloadForm, { preventDefault() {} });
assert.ok(lastAjaxOpts, 'asynctask submitted via ajax');
lastAjaxOpts.success.call(downloadForm, { redirect: 'http://testserver/download/123', success: true });
assert.equal(confirmCheckbox.checked, true, 'checkbox state preserved after async download');
assert.equal(mod.isDirty(confirmForm), true, 'async download only cleans submitted form, not confirmForm');
assert.equal(mod.isDirty(downloadForm), false, 'download form stays clean');
assert.equal(modalCalls.length, 0, 'async download did not trigger unsaved-changes dialog');
assert.equal(pageLocation.href, startHref, 'async download with dirty other form does not directly navigate window');
assert.equal(downloadIframeLoads, 1);
assert.equal(downloadIframeEl.src, 'http://testserver/download/123');

// If download iframe unexpectedly loads an HTML page while another form is dirty, prompt before navigating.
nextModalResult = false;
downloadIframeEl.contentDocument = { contentType: 'text/html', body: { childNodes: [{}] } };
downloadIframeEl.triggerLoad();
await new Promise((resolve) => setTimeout(resolve, 0));
assert.equal(modalCalls.length, 1, 'HTML response inside download iframe triggers confirm');
assert.equal(pageLocation.href, startHref, 'cancelling download HTML redirect stays on page');

nextModalResult = true;
downloadIframeEl.triggerLoad();
await new Promise((resolve) => setTimeout(resolve, 0));
assert.equal(pageLocation.href, 'http://testserver/download/123', 'confirming download HTML redirect navigates');
pageLocation.href = startHref;

// Clean up confirmForm by restoring checkbox (edit-then-restore returns clean).
confirmCheckbox.checked = false;
dispatch('change', { target: confirmCheckbox });
assert.equal(mod.isDirty(confirmForm), false, 'edit-then-restore clears dirty state');

// With no other dirty form, async download navigates directly cleanly.
asyncSubmitHandler.fn.call(downloadForm, { preventDefault() {} });
lastAjaxOpts.success.call(downloadForm, { redirect: 'http://testserver/download/456', success: true });
assert.equal(pageLocation.href, 'http://testserver/download/456', 'download navigates directly when clean');
pageLocation.href = startHref;

// 3. Team permissions: edit -> navigation prompt cancel stays, confirm leaves; save clears only teamForm.
dispatch('focusin', { target: permCheckbox });
permCheckbox.checked = true;
dispatch('change', { target: permCheckbox, isTrusted: true });
assert.equal(mod.isDirty(teamForm), true);

nextModalResult = false;
const modalCallsBeforeBlockedClick = modalCalls.length;
const blockedClick = dispatch('click', { button: 0, target: navLink });
await new Promise((resolve) => setTimeout(resolve, 0));
assert.equal(blockedClick.defaultPrevented, true);
assert.equal(modalCalls.length, modalCallsBeforeBlockedClick + 1);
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

const emptyHrefLink = new FakeEl('a', { href: '' });
nextModalResult = false;
const emptyHrefClick = dispatch('click', { button: 0, target: emptyHrefLink });
await new Promise((resolve) => setTimeout(resolve, 0));
assert.equal(emptyHrefClick.defaultPrevented, true, 'empty href is treated as same-page navigation when dirty');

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

confirmCheckbox.checked = false;
dispatch('change', { target: confirmCheckbox });
pageLocation.href = startHref;
bulkCodes.value = 'CODE-1';
dispatch('input', { target: bulkCodes, isTrusted: true });
asyncSubmitHandler.fn.call(bulkForm, { preventDefault() {} });
bulkCodes.value = 'CODE-DURING';
dispatch('input', { target: bulkCodes, isTrusted: true });
nextModalResult = false;
lastAjaxOpts.success.call(bulkForm, { redirect: blockedRedirect, success: true });
await new Promise((resolve) => setTimeout(resolve, 0));
assert.equal(mod.isDirty(bulkForm), true, 'edits typed during async save stay dirty');
assert.equal(pageLocation.href, startHref, 'in-flight async edits block redirect');
bulkCodes.value = 'CODE-1';
dispatch('input', { target: bulkCodes, isTrusted: true });
assert.equal(mod.isDirty(bulkForm), false, 'restoring the submitted async snapshot returns clean');

// Failed async task (data.success === false) keeps submitted form dirty and passes null
// so even with no other dirty form, redirect is guarded in both immediate and polled callbacks.
confirmCheckbox.checked = false;
dispatch('change', { target: confirmCheckbox });
assert.equal(mod.isDirty(confirmForm), false);
assert.equal(mod.hasOtherDirty(null), false);

dispatch('focusin', { target: bulkCodes });
bulkCodes.value = 'FAILED-CODE';
dispatch('input', { target: bulkCodes });
assert.equal(mod.isDirty(bulkForm), true);
assert.equal(mod.hasOtherDirty(null), true, 'hasOtherDirty(null) excludes nothing');

pageLocation.href = startHref;
asyncSubmitHandler.fn.call(bulkForm, { preventDefault() {} });
nextModalResult = false;
const failedRedirect = 'http://testserver/control/event/org/evt/vouchers/failed/';
lastAjaxOpts.success.call(bulkForm, { redirect: failedRedirect, success: false });
await new Promise((resolve) => setTimeout(resolve, 0));
assert.equal(mod.isDirty(bulkForm), true, 'failed async redirect must not clear submitted form');
assert.equal(pageLocation.href, startHref, 'failed async redirect is guarded when only submitted form is dirty');

// Polled failed async check callback also protects submittedForm by passing null.
asyncSubmitHandler.fn.call(bulkForm, { preventDefault() {} });
lastAjaxOpts.success.call(bulkForm, {
    async_id: 'task-1',
    check_url: 'http://testserver/control/event/org/evt/check/?ajax=1',
});
nextModalResult = false;
globalThis.async_task_check_callback({ ready: true, success: false, redirect: failedRedirect });
await new Promise((resolve) => setTimeout(resolve, 0));
assert.equal(mod.isDirty(bulkForm), true, 'polled async failure preserves submitted form dirty state');
assert.equal(pageLocation.href, startHref, 'polled failed async redirect is guarded');

nextModalResult = true;
globalThis.async_task_check_callback({ ready: true, success: false, redirect: failedRedirect });
await new Promise((resolve) => setTimeout(resolve, 0));
assert.equal(pageLocation.href, failedRedirect, 'confirming failed async redirect proceeds');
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
        this.defaultValue = attrs.defaultValue ?? this.value;
        this.href = attrs.href || '';
        this.parentElement = null;
        this.elements = [];
        this.style = {};
        this._listeners = {};
        this.classList = {
            contains: (c) => (this.attrs.class || '').split(/\s+/).includes(c),
            add() {},
            remove() {},
        };
    }
    hasAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k); }
    getAttribute(k) { return this.hasAttribute(k) ? String(this.attrs[k]) : null; }
    setAttribute(k, v) { this.attrs[k] = String(v); }
    removeAttribute(k) { delete this.attrs[k]; }
    addEventListener(t, fn) {
        if (this.tagName === 'IFRAME') {
            const key = this.getAttribute('name') || 'default';
            iframeListeners[key] = iframeListeners[key] || {};
            (iframeListeners[key][t] = iframeListeners[key][t] || []).push(fn);
            return;
        }
        (this._listeners[t] = this._listeners[t] || []).push(fn);
    }
    dispatchEvent() {}
    replaceWith(nextEl) { resultsRegion = nextEl; }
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
            if (sel === '.tab-pane') return null;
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

const altPreviewForm = new FakeEl('form', { method: 'post', id: 'alt-preview-form', target: 'alt-preview-iframe' });
const altInput = new FakeEl('input', { type: 'text', name: 'title', value: 'Draft 1' });
altInput.form = altPreviewForm;
altInput.parentElement = altPreviewForm;
altPreviewForm.elements.push(altInput);

const filterForm = new FakeEl('form', { method: 'get', class: 'filter-form' });
const filterInput = new FakeEl('input', { type: 'text', name: 'q', value: '' });
filterInput.form = filterForm;
filterInput.parentElement = filterForm;
filterForm.elements.push(filterInput);

const previewIframe = new FakeEl('iframe', { id: 'preview-iframe', name: 'preview-iframe' });
const altPreviewIframe = new FakeEl('iframe', { id: 'alt-preview-iframe', name: 'alt-preview-iframe' });

let resultsRegion = new FakeEl('div', { 'data-ajax-results-region': '' });
const paginationLink = new FakeEl('a', { href: '?page=2' });
paginationLink._isPagination = true;

const pageLocation = new URL('http://testserver/control/event/org/evt/invoicing/');
pageLocation.assign = () => {};

globalThis.window = {
    location: pageLocation,
    addEventListener() {},
    setTimeout,
    clearTimeout,
    showConfirmDialog(opts) {
        modalResults.push(opts);
        return Promise.resolve(nextModalResult);
    },
};
globalThis.location = pageLocation;
globalThis.history = { pushState() {}, replaceState() {} };
globalThis.CustomEvent = class { constructor(t, init) { this.type = t; this.detail = init?.detail; } };
globalThis.DOMParser = class {
    parseFromString() {
        const freshRegion = new FakeEl('div', { 'data-ajax-results-region': '' });
        return {
            getElementById: () => null,
            querySelectorAll: () => [],
            querySelector: (sel) => (sel === '[data-ajax-results-region]' ? freshRegion : null),
        };
    }
};
globalThis.document = {
    readyState: 'complete',
    body: null,
    addEventListener(t, fn, cap) {
        docListeners[t] = docListeners[t] || [];
        docListeners[t].push({ fn, cap: Boolean(cap) });
    },
    querySelectorAll(sel) {
        if (sel === 'form') return [invoiceForm, altPreviewForm, filterForm];
        if (sel === 'iframe[name]') return [previewIframe, altPreviewIframe];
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
    return Promise.resolve({ ok: true, text: async () => '<div data-ajax-results-region></div>' });
};
globalThis.FormData = class { entries() { return [][Symbol.iterator](); } };

const mod = await import(pathToFileURL(unsavedPath).href);
await new Promise((resolve) => setTimeout(resolve, 0));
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

// Unprevented ajax-filter controls reach fetch() cleanly under a realistic URL location.
assert.equal(pageLocation.origin, 'http://testserver');
const cleanFilterSubmit = dispatch('submit', { target: filterForm });
assert.equal(cleanFilterSubmit.defaultPrevented, true, 'ajax-filter handles clean filter submit');
await new Promise((resolve) => setTimeout(resolve, 0));
assert.equal(fetchCalls, 1, 'unprevented filter submit reaches fetch');

const cleanPaginationClick = dispatch('click', { button: 0, target: paginationLink });
assert.equal(cleanPaginationClick.defaultPrevented, true, 'ajax-filter handles clean pagination click');
await new Promise((resolve) => setTimeout(resolve, 0));
assert.equal(fetchCalls, 2, 'unprevented pagination click reaches fetch');

// Dirty invoiceForm.
dispatch('focusin', { target: issuerInput });
issuerInput.value = 'Org B';
dispatch('input', { target: issuerInput });
assert.equal(mod.isDirty(invoiceForm), true);

// Non-current target (_blank) must NOT markClean on submit.
dispatch('submit', { target: invoiceForm, submitter: blankSubmitter });
assert.equal(mod.isDirty(invoiceForm), true, '_blank submit keeps form dirty');

// Preview failure cases: generic 500 HTML page (no error markers) and unreadable doc keep original baseline.
previewIframe.contentDocument = {
    contentType: 'text/html',
    body: { textContent: 'Internal Server Error' },
    querySelector: () => null,
};
dispatch('submit', { target: invoiceForm, submitter: previewBtn });
assert.equal(mod.isDirty(invoiceForm), true, 'preview submit keeps form dirty until iframe loads');
(iframeListeners['preview-iframe'].load || []).forEach((fn) => fn());
assert.equal(mod.isDirty(invoiceForm), true, 'generic 500 HTML page must keep original baseline');

previewIframe.contentDocument = null;
dispatch('submit', { target: invoiceForm, submitter: previewBtn });
(iframeListeners['preview-iframe'].load || []).forEach((fn) => fn());
assert.equal(mod.isDirty(invoiceForm), true, 'missing preview document must keep original baseline');

// Editing during pending preview -> success sets baseline to the submitted snapshot (Org B), not current (Org C).
dispatch('submit', { target: invoiceForm, submitter: previewBtn });
issuerInput.value = 'Org C';
dispatch('input', { target: issuerInput });
previewIframe.contentDocument = { contentType: 'application/pdf', querySelector: () => null };
(iframeListeners['preview-iframe'].load || []).forEach((fn) => fn());
assert.equal(mod.isDirty(invoiceForm), true, 'edits after preview submit stay dirty against submitted snapshot');
issuerInput.value = 'Org B';
dispatch('input', { target: issuerInput });
assert.equal(mod.isDirty(invoiceForm), false, 'restoring to submitted snapshot returns clean');

// Chromium PDF wrapper HTML with embed[type="application/pdf"] also counts as preview success for other forms.
altInput.value = 'Draft 2';
dispatch('change', { target: altInput });
assert.equal(mod.isDirty(altPreviewForm), true);
dispatch('submit', { target: altPreviewForm });
altPreviewIframe.contentDocument = {
    contentType: 'text/html',
    querySelector: (sel) => (sel.includes('application/pdf') ? {} : null),
};
(iframeListeners['alt-preview-iframe'].load || []).forEach((fn) => fn());
assert.equal(mod.isDirty(altPreviewForm), false, 'other preview forms recognize PDF embed wrapper');

// Dirty invoiceForm again and verify ajax-filter stops when unsavedChanges calls preventDefault().
issuerInput.value = 'Org D';
dispatch('input', { target: issuerInput });
assert.equal(mod.isDirty(invoiceForm), true);

nextModalResult = false;
const fetchCallsBeforeBlocked = fetchCalls;
const blockedFilterSubmit = dispatch('submit', { target: filterForm });
await new Promise((resolve) => setTimeout(resolve, 0));
assert.equal(blockedFilterSubmit.defaultPrevented, true);
assert.equal(fetchCalls, fetchCallsBeforeBlocked, 'ajax-filter submit handler stops when defaultPrevented');

const blockedPaginationClick = dispatch('click', { button: 0, target: paginationLink });
await new Promise((resolve) => setTimeout(resolve, 0));
assert.equal(blockedPaginationClick.defaultPrevented, true);
assert.equal(fetchCalls, fetchCallsBeforeBlocked, 'ajax-filter pagination handler stops when defaultPrevented');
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
await new Promise((resolve) => setTimeout(resolve, 0));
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


def test_eventyay_common_asynctask_failure_and_refresh_behavior_in_node():
    node = shutil.which('node')
    assert node, 'Node.js is required to verify eventyay-common/js/asynctask.js behavior.'

    node_script = r"""
import assert from 'node:assert/strict';
import { pathToFileURL } from 'node:url';

const [unsavedPath, commonAsynctaskPath] = process.argv.slice(1);

const docListeners = {};
const winListeners = {};
let nextFetchPayloads = [];
let nextModalResult = false;
const modalCalls = [];
const startUrl = 'http://testserver/orga/event/evt/import/';

class FakeEl {
    constructor(tag, attrs = {}) {
        this.tagName = tag.toUpperCase();
        this.attrs = { ...attrs };
        this.name = attrs.name || '';
        this.id = attrs.id || '';
        this.type = attrs.type || '';
        this.value = attrs.value ?? '';
        this.defaultValue = attrs.defaultValue ?? this.value;
        this.href = attrs.href || '';
        this.parentElement = null;
        this.dataset = {};
        this.elements = [];
        this.classList = {
            _s: new Set(),
            add(c) { this._s.add(c); },
            remove(c) { this._s.delete(c); },
            toggle() {},
            contains(c) { return this._s.has(c); },
        };
    }
    hasAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k); }
    getAttribute(k) { return this.hasAttribute(k) ? String(this.attrs[k]) : null; }
    setAttribute(k, v) { this.attrs[k] = String(v); }
    closest(sel) {
        let cur = this;
        while (cur) {
            if (sel === 'form' && cur.tagName === 'FORM') return cur;
            if (sel === 'form[data-import-task]' && cur.tagName === 'FORM' && cur.hasAttribute('data-import-task')) {
                return cur;
            }
            if (sel === '[data-unsaved-ignore]' && cur.hasAttribute('data-unsaved-ignore')) return cur;
            if (sel === 'a[href]' && cur.tagName === 'A' && cur.hasAttribute('href')) return cur;
            cur = cur.parentElement;
        }
        return null;
    }
}

const importForm = new FakeEl('form', {
    method: 'post',
    action: '/orga/event/evt/import/run/',
    'data-import-task': '',
});
const notesInput = new FakeEl('input', { type: 'text', name: 'notes', value: 'orig' });
notesInput.form = importForm;
importForm.elements.push(notesInput);

const otherForm = new FakeEl('form', { method: 'post', id: 'other-form' });
const otherInput = new FakeEl('input', { type: 'text', name: 'title', value: 'orig' });
otherInput.form = otherForm;
otherForm.elements.push(otherInput);

const pageLocation = {
    href: startUrl,
    pathname: '/orga/event/evt/import/',
    assign(url) { this.href = url; },
};

const realSetTimeout = globalThis.setTimeout;
globalThis.setTimeout = (fn, ms) => realSetTimeout(fn, Math.min(ms || 0, 5));
globalThis.window = {
    location: pageLocation,
    addEventListener(t, fn) { (winListeners[t] = winListeners[t] || []).push(fn); },
    removeEventListener() {},
    setTimeout: globalThis.setTimeout,
    clearTimeout,
    showConfirmDialog(opts) {
        modalCalls.push(opts);
        return Promise.resolve(nextModalResult);
    },
};
globalThis.location = pageLocation;
globalThis.gettext = (s) => s;
globalThis.sessionStorage = {
    _m: new Map(),
    getItem(k) { return this._m.get(k) || null; },
    setItem(k, v) { this._m.set(k, String(v)); },
    removeItem(k) { this._m.delete(k); },
};
globalThis.FormData = class { entries() { return [][Symbol.iterator](); } };
globalThis.URLSearchParams = class {
    constructor() {}
    append() {}
    toString() { return 'ajax=1'; }
};
globalThis.document = {
    readyState: 'complete',
    body: { classList: new FakeEl('body').classList },
    addEventListener(t, fn) { (docListeners[t] = docListeners[t] || []).push(fn); },
    removeEventListener() {},
    querySelectorAll(sel) {
        if (sel === 'form') return [importForm, otherForm];
        return [];
    },
    querySelector: () => null,
    getElementById: () => null,
};
globalThis.fetch = () => {
    const payload = nextFetchPayloads.shift();
    return Promise.resolve({
        ok: true,
        headers: { get: () => 'application/json' },
        json: async () => payload,
    });
};

const mod = await import(pathToFileURL(unsavedPath).href);
await new Promise((resolve) => setTimeout(resolve, 0));
await import(pathToFileURL(commonAsynctaskPath).href);

assert.equal((winListeners.beforeunload || []).length, 0, 'no native beforeunload handler on import/refresh');
assert.equal(globalThis.window.onbeforeunload, undefined, 'no window.onbeforeunload on refresh/close');

const hasOtherDirtyArgs = [];
const markCleanArgs = [];
const resetBaselineArgs = [];
const origHasOtherDirty = globalThis.window.eventyayUnsavedChanges.hasOtherDirty;
const origMarkClean = globalThis.window.eventyayUnsavedChanges.markClean;
const origResetBaseline = globalThis.window.eventyayUnsavedChanges.resetBaseline;
globalThis.window.eventyayUnsavedChanges.hasOtherDirty = (arg) => {
    hasOtherDirtyArgs.push(arg);
    return origHasOtherDirty(arg);
};
globalThis.window.eventyayUnsavedChanges.markClean = (arg) => {
    markCleanArgs.push(arg);
    return origMarkClean(arg);
};
globalThis.window.eventyayUnsavedChanges.resetBaseline = (form, baseline) => {
    resetBaselineArgs.push(form);
    return origResetBaseline(form, baseline);
};

const dispatch = (type, payload) => {
    const evt = {
        defaultPrevented: false,
        preventDefault() { this.defaultPrevented = true; },
        ...payload,
    };
    (docListeners[type] || []).forEach((fn) => fn(evt));
    return evt;
};

// Same-URL in-app navigation link is guarded when otherForm is dirty while browser refresh/close is unblocked.
otherInput.value = 'changed';
dispatch('input', { target: otherInput });
assert.equal(mod.isDirty(otherForm), true);

nextModalResult = false;
const reloadLink = new FakeEl('a', { href: startUrl });
const reloadClick = dispatch('click', { button: 0, target: reloadLink });
await new Promise((resolve) => setTimeout(resolve, 0));
assert.equal(reloadClick.defaultPrevented, true, 'in-app link to current URL triggers app guard when dirty');

// Immediate failure redirect in eventyay-common/js/asynctask.js passes null and skips markClean.
nextFetchPayloads = [{ success: false, redirect: 'http://testserver/orga/event/evt/failed/' }];
nextModalResult = false;
dispatch('submit', { target: importForm });
await new Promise((resolve) => realSetTimeout(resolve, 25));
assert.equal(markCleanArgs.length, 0, 'failed immediate import must not markClean');
assert.equal(resetBaselineArgs.length, 0, 'failed immediate import must not resetBaseline');
    assert.equal(pageLocation.href, startUrl, 'failed immediate import redirect blocks navigation without confirm');

// Polled failure redirect also passes null and skips markClean.
nextFetchPayloads = [
    { async_id: 'imp-fail', check_url: '/orga/event/evt/check/?ajax=1' },
    { ready: true, success: false, redirect: 'http://testserver/orga/event/evt/failed-poll/' },
];
dispatch('submit', { target: importForm });
await new Promise((resolve) => realSetTimeout(resolve, 40));
assert.equal(markCleanArgs.length, 0, 'failed polled import must not markClean');
assert.equal(resetBaselineArgs.length, 0, 'failed polled import must not resetBaseline');
    assert.equal(pageLocation.href, startUrl, 'failed polled import redirect blocks navigation without confirm');

// Clean otherForm and verify polled success marks importForm clean and passes importForm (excluding nothing else).
otherInput.value = 'orig';
dispatch('input', { target: otherInput });
assert.equal(mod.isDirty(otherForm), false);

nextFetchPayloads = [
    { async_id: 'imp-1', check_url: '/orga/event/evt/check/?ajax=1' },
    { ready: true, success: true, redirect: 'http://testserver/orga/event/evt/done/' },
];
dispatch('submit', { target: importForm });
await new Promise((resolve) => realSetTimeout(resolve, 40));
    assert.deepEqual(resetBaselineArgs, [importForm], 'polled import success resets submittedForm baseline');
    assert.equal(pageLocation.href, 'http://testserver/orga/event/evt/done/');
"""
    result = subprocess.run(
        [
            node,
            '--input-type=module',
            '-e',
            node_script,
            str(REPO_APP_DIR / 'eventyay/static/common/js/unsavedChanges.js'),
            str(REPO_APP_DIR / 'eventyay/static/eventyay-common/js/asynctask.js'),
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, f'{result.stdout}\n{result.stderr}'


@pytest.mark.django_db
def test_invoice_settings_validation_failure_and_preview_workflow(client, owner, organizer, ended_event):
    _open_session(client, owner)
    invoice_url = reverse(
        'control:event.settings.invoice',
        kwargs={'organizer': organizer.slug, 'event': ended_event.slug},
    )
    get_resp = client.get(invoice_url)
    assert get_resp.status_code == 200
    get_html = get_resp.content.decode()
    assert 'formtarget="preview-iframe"' in get_html
    assert 'jquery.are-you-sure.js' not in get_html

    # Failed save preserves user input in the response rather than marking clean or redirecting.
    invalid_resp = client.post(
        invoice_url,
        {
            'invoice_address_from_name': 'Custom Issuer Name',
            'invoice_numbers_counter_length': 'not-a-number',
        },
    )
    assert invalid_resp.status_code == 200
    invalid_html = invalid_resp.content.decode()
    assert 'has-error' in invalid_html
    assert 'Custom Issuer Name' in invalid_html


@pytest.mark.django_db
def test_orders_filter_workflow_has_no_leave_site_warning(client, owner, organizer, ended_event):
    _open_session(client, owner)
    orders_url = reverse(
        'control:event.orders',
        kwargs={'organizer': organizer.slug, 'event': ended_event.slug},
    )
    resp = client.get(orders_url, {'status': 'p'})
    assert resp.status_code == 200
    html = resp.content.decode()
    assert 'filter-form' in html
    assert 'class="advanced-filter-post-form" data-unsaved-ignore' in html
    assert 'jquery.are-you-sure.js' not in html


def test_review_assignment_direction_switch_guards_dirty_form_in_node():
    node = shutil.which('node')
    assert node, 'Node.js is required to verify reviewAssignment.js behavior.'

    node_script = r"""
import assert from 'node:assert/strict';
import fs from 'node:fs';
import { pathToFileURL } from 'node:url';
import vm from 'node:vm';

const [unsavedPath, reviewAssignmentPath] = process.argv.slice(1);

const docListeners = {};
const selectListeners = {};
const modalCalls = [];
let nextModalResult = false;
let nativeSubmits = 0;

class FakeEl {
    constructor(tag, attrs = {}) {
        this.tagName = tag.toUpperCase();
        this.attrs = { ...attrs };
        this.name = attrs.name || '';
        this.id = attrs.id || '';
        this.type = attrs.type || '';
        this.value = attrs.value ?? '';
        this.defaultValue = attrs.defaultValue ?? this.value;
        this.checked = Boolean(attrs.checked);
        this.defaultChecked = Object.prototype.hasOwnProperty.call(attrs, 'defaultChecked')
            ? Boolean(attrs.defaultChecked)
            : this.checked;
        this.elements = [];
        this.parentElement = null;
        this.dataset = {};
        this._listeners = {};
    }
    hasAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k); }
    getAttribute(k) { return this.hasAttribute(k) ? String(this.attrs[k]) : null; }
    setAttribute(k, v) { this.attrs[k] = String(v); }
    addEventListener(t, fn) {
        if (this.tagName === 'SELECT') {
            (selectListeners[t] = selectListeners[t] || []).push(fn);
            return;
        }
        (this._listeners[t] = this._listeners[t] || []).push(fn);
    }
    dispatchEvent(evt) {
        (this._listeners[evt.type] || []).forEach((fn) => fn(evt));
        return true;
    }
    closest(sel) {
        if (sel === 'form') return this.tagName === 'FORM' ? this : this.form || null;
        return null;
    }
}

const directionForm = new FakeEl('form', { id: 'direction', method: 'get' });
const directionSelect = new FakeEl('select', { name: 'direction', value: 'reviewer' });
directionSelect.form = directionForm;
directionForm.elements.push(directionSelect);

const assignmentForm = new FakeEl('form', { method: 'post', id: 'assignment-form' });
const assignmentInput = new FakeEl('input', { type: 'text', name: 'assign', defaultValue: '', value: '' });
assignmentInput.form = assignmentForm;
assignmentForm.elements.push(assignmentInput);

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

directionForm.requestSubmit = () => {
    const evt = dispatch('submit', { target: directionForm });
    if (!evt.defaultPrevented) nativeSubmits += 1;
};
directionForm.submit = () => { nativeSubmits += 1; };

globalThis.window = {
    location: new URL('http://testserver/orga/event/evt/reviews/assign/'),
    addEventListener() {},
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
    addEventListener(t, fn, cap) {
        docListeners[t] = docListeners[t] || [];
        docListeners[t].push({ fn, cap: Boolean(cap) });
    },
    querySelector(sel) {
        return sel === '#direction select' ? directionSelect : null;
    },
    querySelectorAll(sel) {
        return sel === 'form' ? [directionForm, assignmentForm] : [];
    },
    getElementById: () => null,
};
globalThis.onReady = (fn) => fn();
globalThis.CustomEvent = class {
    constructor(type) { this.type = type; }
};

const mod = await import(pathToFileURL(unsavedPath).href);
await new Promise((resolve) => setTimeout(resolve, 0));
vm.runInThisContext(fs.readFileSync(reviewAssignmentPath, 'utf8'), { filename: reviewAssignmentPath });

// Dirty the assignment POST form, then change #direction select.
assignmentInput.value = 'reviewer-1';
dispatch('input', { target: assignmentInput });
assert.equal(mod.isDirty(assignmentForm), true);

nextModalResult = false;
directionSelect.value = 'submission';
(selectListeners.change || []).forEach((fn) => fn({ target: directionSelect }));
await new Promise((resolve) => setTimeout(resolve, 0));
assert.equal(modalCalls.length, 1, 'reviewAssignment direction change triggers unsaved guard');
assert.equal(nativeSubmits, 0, 'cancelling confirm blocks direction form navigation submit');
assert.equal(directionSelect.value, 'reviewer', 'cancelling restores the previous direction option');

nextModalResult = true;
(selectListeners.change || []).forEach((fn) => fn({ target: directionSelect }));
await new Promise((resolve) => setTimeout(resolve, 0));
assert.equal(modalCalls.length, 2);
assert.equal(nativeSubmits, 1, 'confirming allows direction form requestSubmit to proceed');
"""
    result = subprocess.run(
        [
            node,
            '--input-type=module',
            '-e',
            node_script,
            str(REPO_APP_DIR / 'eventyay/static/common/js/unsavedChanges.js'),
            str(REPO_APP_DIR / 'eventyay/static/orga/js/reviewAssignment.js'),
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, f'{result.stdout}\n{result.stderr}'


def test_confirm_dialog_async_snapshot_and_preview_queue_in_node():
    node = shutil.which('node')
    assert node, 'Node.js is required to verify confirm, async snapshot, and preview queue behavior.'

    node_script = r"""
import assert from 'node:assert/strict';
import fs from 'node:fs';
import { pathToFileURL } from 'node:url';
import vm from 'node:vm';

const [unsavedPath, confirmPath] = process.argv.slice(1);
const docListeners = {};
const submitted = [];

class FakeEl {
    constructor(tag, attrs = {}) {
        this.tagName = tag.toUpperCase();
        this.attrs = { ...attrs };
        this.name = attrs.name || '';
        this.id = attrs.id || '';
        this.type = attrs.type || '';
        this.value = attrs.value ?? '';
        this.defaultValue = attrs.defaultValue ?? this.value;
        this.dataset = { confirm: attrs['data-confirm'] || '' };
        this.elements = [];
        this.form = null;
        this.method = attrs.method || 'get';
    }
    hasAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k); }
    getAttribute(k) { return this.hasAttribute(k) ? String(this.attrs[k]) : null; }
    setAttribute(k, v) { this.attrs[k] = String(v); }
    matches(sel) { return sel === 'form[data-confirm]' && this.hasAttribute('data-confirm'); }
    closest(sel) { return sel === 'form' ? (this.tagName === 'FORM' ? this : this.form) : null; }
    requestSubmit() {
        const evt = dispatch('submit', { target: this });
        if (!evt.defaultPrevented) submitted.push(this.id);
    }
    submit() { submitted.push(this.id); }
}

const dirtyForm = new FakeEl('form', { method: 'post', id: 'settings-form' });
const dirtyInput = new FakeEl('input', { type: 'text', name: 'title', value: 'orig' });
dirtyInput.form = dirtyForm;
dirtyForm.elements.push(dirtyInput);

const confirmForm = new FakeEl('form', { method: 'post', id: 'delete-form', 'data-confirm': 'Delete everything?' });

const previewForm = new FakeEl('form', { method: 'post', id: 'preview-form' });
const previewInput = new FakeEl('input', { type: 'text', name: 'issuer', value: 'Org A' });
previewInput.form = previewForm;
previewForm.elements.push(previewInput);
const previewBtn = new FakeEl('button', { type: 'submit', formtarget: 'preview-iframe' });
previewBtn.form = previewForm;

const iframeListeners = [];
const previewIframe = {
    getAttribute: (k) => (k === 'name' ? 'preview-iframe' : null),
    addEventListener(t, fn) { if (t === 'load') iframeListeners.push(fn); },
    contentDocument: { contentType: 'application/pdf', querySelector: () => null },
};

const listenersFor = () => ({
    _listeners: {},
    addEventListener(t, fn) { (this._listeners[t] = this._listeners[t] || []).push(fn); },
    removeEventListener(t, fn) { this._listeners[t] = (this._listeners[t] || []).filter((f) => f !== fn); },
    click() { (this._listeners.click || []).forEach((fn) => fn({ target: this })); },
    focus() {},
    textContent: '',
    className: '',
});
const dialogEl = {
    open: false,
    showModal() { this.open = true; },
    close() { this.open = false; },
    addEventListener() {},
    removeEventListener() {},
};
const titleEl = { textContent: '' };
const messageEl = { textContent: '' };
const confirmBtn = listenersFor();
const cancelBtn = listenersFor();

globalThis.window = {
    location: { href: 'http://testserver/control/', assign() {} },
    addEventListener() {},
    setTimeout,
    clearTimeout,
};
globalThis.location = globalThis.window.location;
globalThis.gettext = (s) => s;
globalThis.HTMLElement = FakeEl;
globalThis.document = {
    readyState: 'complete',
    body: null,
    addEventListener(t, fn, cap) {
        docListeners[t] = docListeners[t] || [];
        docListeners[t].push({ fn, cap: Boolean(cap) });
    },
    querySelectorAll(sel) {
        if (sel === 'form') return [dirtyForm, confirmForm, previewForm];
        if (sel === 'iframe[name]') return [previewIframe];
        return [];
    },
    querySelector: () => null,
    getElementById(id) {
        return {
            'pretix-confirm-dialog': dialogEl,
            'pretix-confirm-dialog-title': titleEl,
            'pretix-confirm-dialog-message': messageEl,
            'pretix-confirm-dialog-confirm': confirmBtn,
            'pretix-confirm-dialog-cancel': cancelBtn,
        }[id] || null;
    },
};

const dispatch = (type, payload) => {
    const evt = {
        defaultPrevented: false,
        preventDefault() { this.defaultPrevented = true; },
        stopPropagation() {},
        ...payload,
    };
    const handlers = (docListeners[type] || []).slice().sort((a, b) => Number(b.cap) - Number(a.cap));
    handlers.forEach((entry) => entry.fn(evt));
    return evt;
};

const mod = await import(pathToFileURL(unsavedPath).href);
await new Promise((resolve) => setTimeout(resolve, 0));
vm.runInThisContext(fs.readFileSync(confirmPath, 'utf8'), { filename: confirmPath });

dirtyInput.value = 'changed';
dispatch('input', { target: dirtyInput, isTrusted: true });
assert.equal(mod.isDirty(dirtyForm), true);

dispatch('submit', { target: confirmForm });
assert.equal(dialogEl.open, true, 'destructive confirm opens first');
confirmBtn.click();
await new Promise((resolve) => setTimeout(resolve, 0));
await new Promise((resolve) => setTimeout(resolve, 0));
assert.equal(dialogEl.open, true, 'unsaved-changes confirm opens after destructive confirm');
confirmBtn.click();
await new Promise((resolve) => setTimeout(resolve, 0));
assert.deepEqual(submitted, ['delete-form'], 'data-confirm submit completes after both confirmations');

previewInput.value = 'Org B';
dispatch('input', { target: previewInput, isTrusted: true });
dispatch('submit', { target: previewForm, submitter: previewBtn });
previewInput.value = 'Org C';
dispatch('input', { target: previewInput, isTrusted: true });
dispatch('submit', { target: previewForm, submitter: previewBtn });
iframeListeners.forEach((fn) => fn());
assert.equal(mod.isDirty(previewForm), true, 'first preview load must not adopt the later snapshot');
previewInput.value = 'Org B';
dispatch('input', { target: previewInput, isTrusted: true });
assert.equal(mod.isDirty(previewForm), false, 'restoring the first preview snapshot returns clean');
"""
    result = subprocess.run(
        [
            node,
            '--input-type=module',
            '-e',
            node_script,
            str(REPO_APP_DIR / 'eventyay/static/common/js/unsavedChanges.js'),
            str(REPO_APP_DIR / 'eventyay/static/pretixcontrol/js/ui/confirmDialog.js'),
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, f'{result.stdout}\n{result.stderr}'


def test_admin_pages_language_switcher_handlers_in_node():
    node = shutil.which('node')
    assert node, 'Node.js is required to verify admin-pages-language-switcher.js behavior.'

    node_script = r"""
import assert from 'node:assert/strict';
import fs from 'node:fs';
import { pathToFileURL } from 'node:url';
import vm from 'node:vm';

const [unsavedPath, switcherPath] = process.argv.slice(1);

const docListeners = {};
const modalCalls = [];
const confirmPrompts = [];
const submitted = [];
let nextModalResult = false;
let nextWindowConfirm = true;

class FakeEl {
    constructor(tag, attrs = {}) {
        this.tagName = tag.toUpperCase();
        this.attrs = { ...attrs };
        this.name = attrs.name || '';
        this.id = attrs.id || '';
        this.type = attrs.type || '';
        this.value = attrs.value ?? '';
        this.defaultValue = attrs.defaultValue ?? this.value;
        this.style = {};
        this.children = [];
        this.parentElement = null;
        this.form = null;
        this.dataset = {};
        this.hidden = false;
        this.noValidate = false;
        this.formNoValidate = Object.prototype.hasOwnProperty.call(attrs, 'formnovalidate');
        this.valid = attrs.valid !== false;
        this._listeners = {};
        this._classes = new Set(attrs.class ? String(attrs.class).split(/\s+/).filter(Boolean) : []);
        this.classList = {
            toggle: (cls, force) => {
                const add = force === undefined ? !this._classes.has(cls) : Boolean(force);
                if (add) this._classes.add(cls);
                else this._classes.delete(cls);
            },
            contains: (cls) => this._classes.has(cls),
        };
    }
    get className() {
        return Array.from(this._classes).join(' ');
    }
    set className(val) {
        this._classes = new Set(String(val || '').split(/\s+/).filter(Boolean));
    }
    get elements() {
        const out = [];
        const walk = (node) => {
            node.children.forEach((child) => {
                if (['INPUT', 'SELECT', 'TEXTAREA', 'BUTTON'].includes(child.tagName)) out.push(child);
                walk(child);
            });
        };
        walk(this);
        return out;
    }
    hasAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k); }
    getAttribute(k) { return this.hasAttribute(k) ? String(this.attrs[k]) : null; }
    setAttribute(k, v) {
        this.attrs[k] = String(v);
        if (k === 'name') this.name = String(v);
        if (k === 'type') this.type = String(v);
        if (k === 'formnovalidate') this.formNoValidate = true;
    }
    removeAttribute(k) {
        delete this.attrs[k];
        if (k === 'hidden') this.hidden = false;
    }
    appendChild(child) {
        child.parentElement = this;
        const ownerForm = this.tagName === 'FORM' ? this : this.closest('form');
        if (ownerForm) {
            const setForm = (n) => {
                n.form = ownerForm;
                n.children.forEach(setForm);
            };
            setForm(child);
        }
        this.children.push(child);
        return child;
    }
    remove() {
        if (!this.parentElement) return;
        this.parentElement.children = this.parentElement.children.filter((c) => c !== this);
        this.parentElement = null;
        this.form = null;
    }
    cloneNode() {
        return new FakeEl(this.tagName.toLowerCase(), { ...this.attrs, value: this.value });
    }
    addEventListener(t, fn, options = false) {
        const once = typeof options === 'object' ? Boolean(options && options.once) : false;
        (this._listeners[t] = this._listeners[t] || []).push({ fn, once });
    }
    removeEventListener(t, fn) {
        this._listeners[t] = (this._listeners[t] || []).filter((entry) => entry.fn !== fn);
    }
    dispatchEvent(evt) {
        const list = this._listeners[evt.type] || [];
        list.slice().forEach((entry) => {
            if (entry.once) {
                this._listeners[evt.type] = (this._listeners[evt.type] || []).filter((e) => e !== entry);
            }
            entry.fn(evt);
        });
        return true;
    }
    closest(sel) {
        let cur = this;
        while (cur) {
            if (sel === 'form' && cur.tagName === 'FORM') return cur;
            if (sel.startsWith('.') && cur.classList.contains(sel.slice(1))) return cur;
            if (sel.startsWith('[') && sel.endsWith(']') && cur.hasAttribute(sel.slice(1, -1))) return cur;
            cur = cur.parentElement;
        }
        return null;
    }
    querySelectorAll(sel) {
        const matches = [];
        const match = (el) => {
            if (sel.startsWith('.')) return el.classList.contains(sel.slice(1));
            if (sel.startsWith('[') && sel.endsWith(']')) return el.hasAttribute(sel.slice(1, -1));
            return false;
        };
        const walk = (node) => {
            node.children.forEach((child) => {
                if (match(child)) matches.push(child);
                walk(child);
            });
        };
        walk(this);
        return matches;
    }
    querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
    checkValidity() {
        return this.elements.every((el) => el.valid !== false);
    }
}

const bodyEl = new FakeEl('body');

const dispatch = (type, payload) => {
    const evt = {
        defaultPrevented: false,
        preventDefault() { this.defaultPrevented = true; },
        stopPropagation() {},
        ...payload,
    };
    const handlers = (docListeners[type] || []).slice().sort((a, b) => Number(b.cap) - Number(a.cap));
    handlers.forEach((entry) => entry.fn(evt));
    return evt;
};

const attachFormSubmit = (form) => {
    form.requestSubmit = (submitter = null) => {
        const bypassValidation = Boolean(
            form.noValidate || (submitter && (submitter.formNoValidate || submitter.hasAttribute('formnovalidate')))
        );
        if (!bypassValidation && !form.checkValidity()) {
            return;
        }
        const evt = dispatch('submit', { target: form, submitter });
        if (!evt.defaultPrevented) {
            submitted.push({
                action: form.action || form.getAttribute('action') || '',
                submitterNoValidate: bypassValidation,
                fields: form.elements
                    .filter((el) => el.name)
                    .map((el) => [el.name, el.value]),
            });
        }
    };
    form.submit = () => {
        submitted.push({
            action: form.action || form.getAttribute('action') || '',
            submitterNoValidate: true,
            fields: form.elements.filter((el) => el.name).map((el) => [el.name, el.value]),
        });
    };
};

const settingsForm = new FakeEl('form', { method: 'post', id: 'pages-form', action: '/control/admin/pages/' });
settingsForm.action = '/control/admin/pages/';
attachFormSubmit(settingsForm);

const csrfInput = new FakeEl('input', { type: 'hidden', name: 'csrfmiddlewaretoken', value: 'tok123' });
const existingLocaleEn = new FakeEl('input', { type: 'hidden', name: 'page_locales', value: 'en' });
const existingLocaleDe = new FakeEl('input', { type: 'hidden', name: 'page_locales', value: 'de' });
const invalidField = new FakeEl('input', { type: 'text', name: 'required_title', value: '', valid: false });
const saveBtn = new FakeEl('button', { type: 'submit', id: 'save-btn' });
const switcher = new FakeEl('div', {
    class: 'page-language-switcher',
    'data-page-language-switcher': '',
    'data-remove-url': '/control/admin/pages/locale/remove/',
});

const makePill = (locale, labelText) => {
    const pill = new FakeEl('button', { type: 'button', class: 'page-language-pill', 'data-locale': locale });
    const label = new FakeEl('span', { class: 'page-language-pill-name' });
    label.textContent = labelText;
    pill.appendChild(label);
    return pill;
};
const pillsWrap = new FakeEl('div', { class: 'page-language-pills' });
const pillEn = makePill('en', 'English');
const pillFr = makePill('fr', 'French');
pillsWrap.appendChild(pillEn);
pillsWrap.appendChild(pillFr);

const addSelect = new FakeEl('select', { class: 'page-language-add' });
switcher.appendChild(pillsWrap);
switcher.appendChild(addSelect);
settingsForm.appendChild(csrfInput);
settingsForm.appendChild(existingLocaleEn);
settingsForm.appendChild(existingLocaleDe);
settingsForm.appendChild(switcher);
settingsForm.appendChild(invalidField);
settingsForm.appendChild(saveBtn);

const otherForm = new FakeEl('form', { method: 'post', id: 'other-form' });
attachFormSubmit(otherForm);
const otherInput = new FakeEl('input', { type: 'text', name: 'other_name', defaultValue: 'A', value: 'A' });
otherForm.appendChild(otherInput);

bodyEl.appendChild(settingsForm);
bodyEl.appendChild(otherForm);

globalThis.window = {
    location: new URL('http://testserver/control/admin/pages/'),
    addEventListener() {},
    confirm(msg) {
        confirmPrompts.push(msg);
        return nextWindowConfirm;
    },
    setTimeout,
    clearTimeout,
    showConfirmDialog(opts) {
        modalCalls.push(opts);
        return Promise.resolve(nextModalResult);
    },
};
globalThis.document = {
    readyState: 'complete',
    body: bodyEl,
    createElement(tag) {
        const el = new FakeEl(tag);
        if (el.tagName === 'FORM') attachFormSubmit(el);
        return el;
    },
    addEventListener(t, fn, cap) {
        docListeners[t] = docListeners[t] || [];
        docListeners[t].push({ fn, cap: Boolean(cap) });
    },
    querySelector(sel) {
        if (sel === '[name=csrfmiddlewaretoken]') return csrfInput;
        return null;
    },
    querySelectorAll(sel) {
        if (sel === 'form') return bodyEl.children.filter((c) => c.tagName === 'FORM');
        if (sel === '[data-page-language-switcher]') return [switcher];
        return [];
    },
    getElementById: () => null,
};
globalThis.CustomEvent = class {
    constructor(type) { this.type = type; }
};
globalThis.lightbox = { init() {} };

const mod = await import(pathToFileURL(unsavedPath).href);
await new Promise((resolve) => setTimeout(resolve, 0));
vm.runInThisContext(fs.readFileSync(switcherPath, 'utf8'), { filename: switcherPath });

// Ordinary save stays blocked by invalidField constraint validation.
settingsForm.requestSubmit(saveBtn);
assert.equal(submitted.length, 0, 'ordinary save must still respect browser validation');

// (a) Adding a language while invalidField is invalid bypasses validation and submits page_locales.
addSelect.value = 'it';
addSelect.dispatchEvent({ type: 'change', target: addSelect });
assert.equal(submitted.length, 1, 'adding language submits even when another field is invalid');
assert.equal(submitted[0].submitterNoValidate, true);
assert.deepEqual(
    submitted[0].fields.filter(([k]) => k === 'page_locales'),
    [['page_locales', 'en'], ['page_locales', 'de'], ['page_locales', 'it']],
);
assert.equal(settingsForm.noValidate, false, 'form.noValidate must remain false for ordinary saves');

// Ordinary save is still blocked after adding a language.
settingsForm.requestSubmit(saveBtn);
assert.equal(submitted.length, 1, 'ordinary save still fails validation after language add action');

// Isolate the second add from the first simulated submit's leftover cleanup artifacts.
delete settingsForm._listeners['unsavedchanges:stay'];
settingsForm.elements.filter((el) => el.hasAttribute('formnovalidate')).forEach((el) => el.remove());

// (a2) Adding a language while another form is dirty prompts and cancelling removes staged input.
otherInput.value = 'B';
dispatch('input', { target: otherInput, isTrusted: true });
assert.equal(mod.isDirty(otherForm), true);
nextModalResult = false;
addSelect.value = 'es';
addSelect.dispatchEvent({ type: 'change', target: addSelect });
await new Promise((resolve) => setTimeout(resolve, 0));
assert.equal(modalCalls.length, 1, 'guard prompts when adding language with another dirty form');
assert.equal(submitted.length, 1, 'cancelling confirmation blocks language add submission');
assert.deepEqual(
    settingsForm.elements.filter((el) => el.name === 'page_locales').map((el) => el.value),
    ['en', 'de'],
    'cancelling confirmation removes only the staged page_locales input and keeps existing ones',
);
assert.equal(existingLocaleEn.parentElement, settingsForm, 'existing en locale input stays in form');
assert.equal(existingLocaleDe.parentElement, settingsForm, 'existing de locale input stays in form');
assert.equal(
    settingsForm.elements.some((el) => el.hasAttribute('formnovalidate')),
    false,
    'cancelling confirmation removes temporary formnovalidate submitter',
);
assert.equal(addSelect.value, '', 'cancelling confirmation resets add-language select');
assert.equal(
    (settingsForm._listeners['unsavedchanges:stay'] || []).length,
    0,
    'once-listener is removed after firing on unsavedchanges:stay',
);

// (b) Removing a language while another form is dirty prompts and cancelling leaves no hidden input.
const frRemoveBtn = pillFr.querySelector('.page-language-pill-remove');
assert.ok(frRemoveBtn, 'remove button rendered on language pill');
frRemoveBtn.dispatchEvent({ type: 'click', target: frRemoveBtn, stopPropagation() {} });
await new Promise((resolve) => setTimeout(resolve, 0));
assert.equal(confirmPrompts.length, 1, 'language removal asks window.confirm first');
assert.equal(modalCalls.length, 2, 'language removal triggers unsaved-changes guard when other form is dirty');
assert.equal(submitted.length, 1, 'cancelling guard blocks remove POST');
assert.equal(
    bodyEl.children.some((el) => el.tagName === 'FORM' && el !== settingsForm && el !== otherForm),
    false,
    'cancelling remove leaves no dynamic remove form or hidden locale input in document.body',
);

// Confirming removal proceeds with locale=fr and validation bypassed.
nextModalResult = true;
frRemoveBtn.dispatchEvent({ type: 'click', target: frRemoveBtn, stopPropagation() {} });
await new Promise((resolve) => setTimeout(resolve, 0));
assert.equal(modalCalls.length, 3);
assert.equal(submitted.length, 2);
assert.equal(submitted[1].action, 'http://testserver/control/admin/pages/locale/remove/');
assert.equal(submitted[1].submitterNoValidate, true);
assert.deepEqual(submitted[1].fields.find(([k]) => k === 'locale'), ['locale', 'fr']);
"""
    result = subprocess.run(
        [
            node,
            '--input-type=module',
            '-e',
            node_script,
            str(REPO_APP_DIR / 'eventyay/static/common/js/unsavedChanges.js'),
            str(REPO_APP_DIR / 'eventyay/static/control/js/admin-pages-language-switcher.js'),
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, f'{result.stdout}\n{result.stderr}'


def test_ajax_filter_sort_search_and_next_inputs_preserve_dirty_state_in_node():
    node = shutil.which('node')
    assert node, 'Node.js is required to verify ajax-filter.js and unsavedChanges.js behavior.'

    node_script = r"""
import assert from 'node:assert/strict';
import fs from 'node:fs';
import { pathToFileURL } from 'node:url';
import vm from 'node:vm';

const [unsavedPath, ajaxFilterPath] = process.argv.slice(1);

const docListeners = {};
const fetchCalls = [];
const modalCalls = [];
const navAssigns = [];
const pushStateCalls = [];
let nextModalResult = false;
let currentUrl = 'http://testserver/control/event/org/evt/orders/';

class FakeEl {
    constructor(tag, attrs = {}) {
        this.tagName = tag.toUpperCase();
        this.attrs = { ...attrs };
        this.name = attrs.name || '';
        this.id = attrs.id || '';
        this.type = attrs.type || '';
        this.value = attrs.value ?? '';
        this.defaultValue = attrs.defaultValue ?? this.value;
        this.href = attrs.href || '';
        this.style = {};
        this.children = [];
        this.parentElement = null;
        this.form = null;
        this.dataset = {};
        this.textContent = '';
        this._listeners = {};
        this._classes = new Set(attrs.class ? String(attrs.class).split(/\s+/).filter(Boolean) : []);
        this.classList = {
            contains: (cls) => this._classes.has(cls),
            add: (cls) => this._classes.add(cls),
            remove: (cls) => this._classes.delete(cls),
        };
    }
    get elements() {
        const out = [];
        const walk = (node) => {
            node.children.forEach((child) => {
                if (['INPUT', 'SELECT', 'TEXTAREA', 'BUTTON'].includes(child.tagName)) out.push(child);
                walk(child);
            });
        };
        walk(this);
        return out;
    }
    hasAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k); }
    getAttribute(k) { return this.hasAttribute(k) ? String(this.attrs[k]) : null; }
    setAttribute(k, v) { this.attrs[k] = String(v); }
    removeAttribute(k) { delete this.attrs[k]; }
    appendChild(child) {
        child.parentElement = this;
        const ownerForm = this.tagName === 'FORM' ? this : this.closest('form');
        if (ownerForm) child.form = ownerForm;
        this.children.push(child);
        return child;
    }
    insertBefore(newNode, refNode) {
        newNode.parentElement = this;
        const idx = this.children.indexOf(refNode);
        if (idx === -1) this.children.push(newNode);
        else this.children.splice(idx, 0, newNode);
        return newNode;
    }
    get nextSibling() {
        if (!this.parentElement) return null;
        const idx = this.parentElement.children.indexOf(this);
        return idx >= 0 ? this.parentElement.children[idx + 1] || null : null;
    }
    get nextElementSibling() { return this.nextSibling; }
    matches(sel) {
        if (sel === '[data-ajax-loading-status]') return this.hasAttribute('data-ajax-loading-status');
        return false;
    }
    contains(el) {
        let cur = el;
        while (cur) {
            if (cur === this) return true;
            cur = cur.parentElement;
        }
        return false;
    }
    replaceWith(newEl) {
        if (!this.parentElement) return;
        const idx = this.parentElement.children.indexOf(this);
        if (idx !== -1) {
            newEl.parentElement = this.parentElement;
            this.parentElement.children.splice(idx, 1, newEl);
            this.parentElement = null;
        }
    }
    closest(sel) {
        let cur = this;
        while (cur) {
            if (sel === 'form' && cur.tagName === 'FORM') return cur;
            if (sel === '.tab-pane' && cur.classList.contains('tab-pane')) return cur;
            if (sel.includes('a[href]') && cur.tagName === 'A' && cur.hasAttribute('href')) {
                if (
                    cur.hasAttribute('data-ajax-sort-link') ||
                    cur.parentElement?.classList.contains('table-sort') ||
                    cur.closest('thead')
                ) {
                    return cur;
                }
            }
            if (sel === 'a[href]' && cur.tagName === 'A' && cur.hasAttribute('href')) return cur;
            cur = cur.parentElement;
        }
        return null;
    }
    querySelectorAll(sel) {
        const out = [];
        const walk = (node) => {
            node.children.forEach((child) => {
                if (sel === 'input[name="next"]' && child.tagName === 'INPUT' && child.name === 'next') out.push(child);
                walk(child);
            });
        };
        walk(this);
        return out;
    }
    querySelector() { return null; }
    dispatchEvent() { return true; }
    addEventListener(t, fn) { (this._listeners[t] = this._listeners[t] || []).push(fn); }
    removeEventListener() {}
}

const rootEl = new FakeEl('div');
const filterForm = new FakeEl('form', {
    method: 'get',
    class: 'filter-form',
    action: '/control/event/org/evt/orders/',
});
const queryInput = new FakeEl('input', { type: 'search', name: 'q', value: '' });
filterForm.appendChild(queryInput);

let resultsRegion = new FakeEl('div', { 'data-ajax-results-region': '' });
const sortLink = new FakeEl('a', { href: '?ordering=-code', 'data-ajax-sort-link': '' });
resultsRegion.appendChild(sortLink);

const uneditedForm = new FakeEl('form', { method: 'post', id: 'unedited-form' });
const uneditedNext = new FakeEl('input', {
    type: 'hidden',
    name: 'next',
    value: '/control/event/org/evt/orders/',
    defaultValue: '/control/event/org/evt/orders/',
});
const uneditedNote = new FakeEl('input', { type: 'text', name: 'note', value: 'Init', defaultValue: 'Init' });
uneditedForm.appendChild(uneditedNext);
uneditedForm.appendChild(uneditedNote);

const editedForm = new FakeEl('form', { method: 'post', id: 'edited-form' });
const editedNext = new FakeEl('input', {
    type: 'hidden',
    name: 'next',
    value: '/control/event/org/evt/orders/',
    defaultValue: '/control/event/org/evt/orders/',
});
const editedNote = new FakeEl('input', { type: 'text', name: 'note', value: 'A', defaultValue: 'A' });
editedForm.appendChild(editedNext);
editedForm.appendChild(editedNote);

const navLink = new FakeEl('a', { href: 'http://testserver/control/event/org/evt/settings/' });

rootEl.appendChild(filterForm);
rootEl.appendChild(resultsRegion);
rootEl.appendChild(uneditedForm);
rootEl.appendChild(editedForm);

const pageLocation = {
    get href() { return currentUrl; },
    get origin() { return 'http://testserver'; },
    get pathname() { return new URL(currentUrl).pathname; },
    get search() { return new URL(currentUrl).search; },
    assign(u) { navAssigns.push(u); },
};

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

globalThis.window = {
    location: pageLocation,
    addEventListener() {},
    setTimeout,
    clearTimeout,
    requestAnimationFrame(fn) { fn(); },
    gettext: (s) => s,
    showConfirmDialog(opts) {
        modalCalls.push(opts);
        return Promise.resolve(nextModalResult);
    },
};
globalThis.document = {
    readyState: 'complete',
    activeElement: null,
    location: pageLocation,
    addEventListener(t, fn, cap) {
        docListeners[t] = docListeners[t] || [];
        docListeners[t].push({ fn, cap: Boolean(cap) });
    },
    removeEventListener() {},
    createElement: (tag) => new FakeEl(tag),
    querySelectorAll(sel) {
        if (sel === 'form') return [filterForm, uneditedForm, editedForm];
        if (sel === 'input[name="next"]') return [uneditedNext, editedNext];
        return [];
    },
    querySelector(sel) {
        if (sel === '[data-ajax-results-region]') return resultsRegion;
        return null;
    },
    getElementById: () => null,
};
globalThis.history = {
    pushState(_s, _t, u) {
        currentUrl = new URL(u, currentUrl).href;
        pushStateCalls.push(currentUrl);
    },
};
globalThis.CustomEvent = class {
    constructor(type, init = {}) {
        this.type = type;
        this.detail = init.detail;
    }
};
globalThis.FormData = class {
    constructor(form) {
        this.entries = form.elements.filter((el) => el.name).map((el) => [el.name, el.value]);
    }
    [Symbol.iterator]() { return this.entries[Symbol.iterator](); }
};
globalThis.DOMParser = class {
    parseFromString() {
        const freshRegion = new FakeEl('div', { 'data-ajax-results-region': '' });
        return {
            querySelector: (sel) => (sel === '[data-ajax-results-region]' ? freshRegion : null),
            querySelectorAll: () => [],
        };
    }
};
globalThis.fetch = async (url) => {
    fetchCalls.push(url);
    return {
        ok: true,
        status: 200,
        text: async () => '<html><body><div data-ajax-results-region></div></body></html>',
    };
};

const mod = await import(pathToFileURL(unsavedPath).href);
await new Promise((resolve) => setTimeout(resolve, 0));
vm.runInThisContext(fs.readFileSync(ajaxFilterPath, 'utf8'), { filename: ajaxFilterPath });

// Non-primary or modified sort click must be ignored by dev's handleSortClick guard.
const ctrlSortClick = dispatch('click', { button: 0, ctrlKey: true, target: sortLink });
assert.equal(ctrlSortClick.defaultPrevented, false);
assert.equal(fetchCalls.length, 0);

// Primary click on [data-ajax-sort-link] triggers AJAX sort and updates next inputs.
const primarySortClick = dispatch('click', { button: 0, target: sortLink });
assert.equal(primarySortClick.defaultPrevented, true);
await new Promise((resolve) => setTimeout(resolve, 10));
assert.equal(fetchCalls.length, 1);
assert.equal(uneditedNext.value, '/control/event/org/evt/orders/?ordering=-code');
assert.equal(mod.isDirty(uneditedForm), false, 'AJAX sort must not mark unedited forms dirty');
assert.equal(mod.isDirty(editedForm), false);

// Announcement element was updated after sort.
const statusRegion = rootEl.children.find((el) => el.hasAttribute('data-ajax-loading-status'));
assert.equal(statusRegion.textContent, 'Results updated.');

// Navigating after AJAX sort does not trigger the unsaved-changes prompt.
const cleanNavClick = dispatch('click', { button: 0, target: navLink });
assert.equal(cleanNavClick.defaultPrevented, false);
assert.equal(modalCalls.length, 0);

// Now make a real user edit on editedForm, then confirm an AJAX search submit.
filterForm.requestSubmit = () => dispatch('submit', { target: filterForm });
editedNote.value = 'User Edit';
dispatch('input', { target: editedNote, isTrusted: true });
assert.equal(mod.isDirty(editedForm), true);

nextModalResult = true;
queryInput.value = 'alice';
const searchSubmit = dispatch('submit', { target: filterForm });
assert.equal(searchSubmit.defaultPrevented, true);
await new Promise((resolve) => setTimeout(resolve, 20));
assert.equal(modalCalls.length, 1, 'search submit with another dirty form prompts first');
assert.equal(fetchCalls.length, 2);
assert.equal(editedNext.value, '/control/event/org/evt/orders/?q=alice');
assert.equal(uneditedNext.value, '/control/event/org/evt/orders/?q=alice');
assert.equal(mod.isDirty(uneditedForm), false, 'unedited form remains clean after AJAX search');
assert.equal(mod.isDirty(editedForm), true, 'updateNextInputs must not hide real user edits');

const dirtyNavClick = dispatch('click', { button: 0, target: navLink });
await new Promise((resolve) => setTimeout(resolve, 0));
assert.equal(dirtyNavClick.defaultPrevented, true, 'navigating after search still prompts for genuine edit');
assert.equal(modalCalls.length, 2);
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


def test_should_ignore_link_toggles_and_single_gettext_in_node():
    node = shutil.which('node')
    assert node, 'Node.js is required to verify shouldIgnoreLink and single gettext behavior.'

    node_script = r"""
import assert from 'node:assert/strict';
import { pathToFileURL } from 'node:url';

const [unsavedPath] = process.argv.slice(1);
const docListeners = {};
const dialogEl = {
    open: false,
    attrs: {},
    children: [],
    setAttribute(k, v) { this.attrs[k] = v; },
    append() {},
    appendChild(c) { this.children.push(c); },
    showModal() { this.open = true; },
    close() { this.open = false; },
    addEventListener() {},
    removeEventListener() {},
};
const createdTextEls = {};
const makeBtn = (role) => ({
    role,
    textContent: '',
    className: '',
    type: '',
    listeners: {},
    append() {},
    setAttribute() {},
    addEventListener(t, fn) { (this.listeners[t] = this.listeners[t] || []).push(fn); },
    removeEventListener(t, fn) { this.listeners[t] = (this.listeners[t] || []).filter((f) => f !== fn); },
    click() { (this.listeners.click || []).forEach((fn) => fn({ target: this })); },
    focus() {},
});

class FakeEl {
    constructor(tag, attrs = {}) {
        this.tagName = tag.toUpperCase();
        this.attrs = { ...attrs };
        this.name = attrs.name || '';
        this.id = attrs.id || '';
        this.type = attrs.type || '';
        this.value = attrs.value ?? '';
        this.defaultValue = attrs.defaultValue ?? this.value;
        this.href = attrs.href || '';
        this.elements = [];
        this.form = null;
    }
    hasAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k); }
    getAttribute(k) { return this.hasAttribute(k) ? String(this.attrs[k]) : null; }
    closest(sel) {
        if (sel === 'a[href]') return this.tagName === 'A' ? this : null;
        if (sel === 'form') return this.tagName === 'FORM' ? this : this.form || null;
        return null;
    }
}

const form = new FakeEl('form', { method: 'post', id: 'dirty-form' });
const input = new FakeEl('input', { type: 'text', name: 'title', value: 'A', defaultValue: 'A' });
input.form = form;
form.elements.push(input);

const dialogNodes = {
    'unsaved-changes-dialog': null,
    'unsaved-changes-dialog-title': makeBtn('title'),
    'unsaved-changes-dialog-message': makeBtn('message'),
    'unsaved-changes-dialog-confirm': makeBtn('confirm'),
    'unsaved-changes-dialog-cancel': makeBtn('cancel'),
};
const navAssigns = [];

globalThis.window = {
    location: { href: 'http://testserver/orga/event/', assign(u) { navAssigns.push(u); } },
    addEventListener() {},
    setTimeout,
    clearTimeout,
    gettext: (msgid) => `T:${msgid}`,
};
globalThis.document = {
    readyState: 'complete',
    body: {
        append(el) {
            if (el === dialogEl) dialogNodes['unsaved-changes-dialog'] = el;
        },
        appendChild(el) {
            if (el === dialogEl) dialogNodes['unsaved-changes-dialog'] = el;
        },
    },
    location: globalThis.window.location,
    addEventListener(t, fn, cap) {
        docListeners[t] = docListeners[t] || [];
        docListeners[t].push({ fn, cap: Boolean(cap) });
    },
    removeEventListener() {},
    querySelectorAll: (sel) => (sel === 'form' ? [form] : []),
    querySelector: () => null,
    getElementById: (id) => dialogNodes[id] || null,
    createElement(tag) {
        if (tag === 'dialog') return dialogEl;
        const n = makeBtn(tag);
        createdTextEls[tag] = createdTextEls[tag] || [];
        createdTextEls[tag].push(n);
        return n;
    },
};

const dispatch = (type, payload) => {
    const evt = {
        defaultPrevented: false,
        preventDefault() { this.defaultPrevented = true; },
        ...payload,
    };
    (docListeners[type] || []).forEach((entry) => entry.fn(evt));
    return evt;
};

const mod = await import(pathToFileURL(unsavedPath).href);
await new Promise((resolve) => setTimeout(resolve, 0));

input.value = 'Edited';
dispatch('input', { target: input, isTrusted: true });
assert.equal(mod.isDirty(form), true);

// Widget toggles must be ignored and NOT prompt.
for (const [attr, val] of [
    ['data-toggle', 'modal'],
    ['data-bs-toggle', 'tab'],
    ['data-toggle', 'pill'],
    ['data-toggle', 'dropdown'],
    ['data-bs-toggle', 'collapse'],
    ['data-bs-toggle', 'offcanvas'],
]) {
    const link = new FakeEl('a', { href: 'http://testserver/orga/event/other', [attr]: val });
    const click = dispatch('click', { button: 0, target: link });
    assert.equal(click.defaultPrevented, false, `${attr}=${val} should not prompt`);
    assert.equal(dialogEl.open, false);
}

// Tooltip and popover links MUST stay guarded and use single gettext().
for (const [attr, val] of [
    ['data-toggle', 'tooltip'],
    ['data-bs-toggle', 'tooltip'],
    ['data-toggle', 'popover'],
    ['data-bs-toggle', 'popover'],
]) {
    const link = new FakeEl('a', { href: 'http://testserver/orga/event/edit/', [attr]: val });
    const click = dispatch('click', { button: 0, target: link });
    assert.equal(click.defaultPrevented, true, `${attr}=${val} link must stay guarded`);
    assert.equal(dialogEl.open, true);
    assert.equal(dialogNodes['unsaved-changes-dialog-title'].textContent, 'T:Unsaved changes');
    assert.equal(dialogNodes['unsaved-changes-dialog-message'].textContent, 'T:You have unsaved changes!');
    assert.equal(dialogNodes['unsaved-changes-dialog-confirm'].textContent, 'T:Leave page');
    assert.equal(dialogNodes['unsaved-changes-dialog-cancel'].textContent, 'T:Stay on page');
    dialogNodes['unsaved-changes-dialog-cancel'].click();
    await new Promise((resolve) => setTimeout(resolve, 0));
    assert.equal(dialogEl.open, false);
}
assert.equal(navAssigns.length, 0);
"""
    result = subprocess.run(
        [
            node,
            '--input-type=module',
            '-e',
            node_script,
            str(REPO_APP_DIR / 'eventyay/static/common/js/unsavedChanges.js'),
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, f'{result.stdout}\n{result.stderr}'


def test_task_management_asynctask_validation_and_subevent_choice_in_node():
    node = shutil.which('node')
    assert node, 'Node.js is required to verify task_management, asynctask validation, and subevent choice.'

    node_script = r"""
import assert from 'node:assert/strict';
import fs from 'node:fs';
import { pathToFileURL } from 'node:url';
import vm from 'node:vm';

const [unsavedPath, taskMgmtPath, baseAsynctaskPath, mainPath] = process.argv.slice(1);

const docListeners = {};
const jqBodyHandlers = [];
let jqReadyCallbacks = [];
const modalCalls = [];
let nextModalResult = false;
let taskFormValid = true;

class FakeEl {
    constructor(tag, attrs = {}) {
        this.tagName = tag.toUpperCase();
        this.attrs = { ...attrs };
        this.name = attrs.name || '';
        this.id = attrs.id || '';
        this.type = attrs.type || '';
        this.value = attrs.value ?? '';
        this.defaultValue = attrs.defaultValue ?? this.value;
        this.checked = Boolean(attrs.checked);
        this.disabled = Boolean(attrs.disabled);
        this.noValidate = false;
        this.children = [];
        this.parentElement = null;
        this.form = null;
        this.dataset = {};
        this._listeners = {};
        this._classes = new Set(attrs.class ? String(attrs.class).split(/\s+/).filter(Boolean) : []);
        this.classList = {
            contains: (cls) => this._classes.has(cls),
            add: (cls) => this._classes.add(cls),
            remove: (cls) => this._classes.delete(cls),
        };
    }
    get elements() {
        const out = [];
        const walk = (node) => {
            node.children.forEach((child) => {
                if (['INPUT', 'SELECT', 'TEXTAREA', 'BUTTON'].includes(child.tagName)) out.push(child);
                walk(child);
            });
        };
        walk(this);
        return out;
    }
    hasAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k); }
    getAttribute(k) { return this.hasAttribute(k) ? String(this.attrs[k]) : null; }
    setAttribute(k, v) { this.attrs[k] = String(v); }
    appendChild(child) {
        child.parentElement = this;
        const ownerForm = this.tagName === 'FORM' ? this : this.closest('form');
        if (ownerForm) child.form = ownerForm;
        this.children.push(child);
        return child;
    }
    addEventListener(t, fn, options = false) {
        const once = typeof options === 'object' ? Boolean(options && options.once) : false;
        const cap = typeof options === 'object' ? Boolean(options && options.capture) : Boolean(options);
        (this._listeners[t] = this._listeners[t] || []).push({ fn, once, cap });
    }
    removeEventListener(t, fn, options = false) {
        const cap = typeof options === 'object' ? Boolean(options && options.capture) : Boolean(options);
        this._listeners[t] = (this._listeners[t] || []).filter((e) => e.fn !== fn || e.cap !== cap);
    }
    dispatchEvent(evt) {
        (this._listeners[evt.type] || []).slice().forEach((entry) => {
            if (entry.once) {
                this._listeners[evt.type] = (this._listeners[evt.type] || []).filter((e) => e !== entry);
            }
            entry.fn.call(this, evt);
        });
        return true;
    }
    closest(sel) {
        let cur = this;
        while (cur) {
            if (sel === 'form' && cur.tagName === 'FORM') return cur;
            if (sel.startsWith('.') && cur.classList.contains(sel.slice(1))) return cur;
            cur = cur.parentElement;
        }
        return null;
    }
}

const dispatchDoc = (type, payload) => {
    const evt = {
        defaultPrevented: false,
        preventDefault() { this.defaultPrevented = true; },
        ...payload,
    };
    const handlers = (docListeners[type] || []).slice().sort((a, b) => Number(b.cap) - Number(a.cap));
    handlers.forEach((entry) => entry.fn(evt));
    return evt;
};

// 1. task_management.js checkbox & dirty form
const dirtyForm = new FakeEl('form', { method: 'post', id: 'dirty-form' });
const dirtyInput = new FakeEl('input', { type: 'text', name: 'note', value: 'Orig', defaultValue: 'Orig' });
dirtyForm.appendChild(dirtyInput);

const taskForm = new FakeEl('form', { method: 'post', class: 'task-form', id: 'task-form' });
const taskCheckbox = new FakeEl('input', { type: 'checkbox', class: 'task-checkbox', checked: true });
taskForm.appendChild(taskCheckbox);
taskForm.checkValidity = () => taskFormValid;
taskForm.requestSubmit = () => {
    if (!taskForm.checkValidity()) {
        taskForm.dispatchEvent({ type: 'invalid', target: taskCheckbox });
        return;
    }
    dispatchDoc('submit', { target: taskForm });
};

// 2. async validation replacement form & body state
let asyncForm = new FakeEl('form', {
    method: 'post',
    id: 'invoice-form',
    action: '/control/settings/',
    'data-asynctask': '',
});
let asyncCsrf = new FakeEl('input', { type: 'hidden', name: 'csrfmiddlewaretoken', value: 'tok1' });
let asyncTitle = new FakeEl('input', {
    type: 'text',
    name: 'title',
    value: 'Saved Title',
    defaultValue: 'Saved Title',
});
asyncForm.appendChild(asyncCsrf);
asyncForm.appendChild(asyncTitle);

// 3. simple-subevent-choice in main.js
const subeventForm = new FakeEl('form', { method: 'get', id: 'subevent-form' });
const subeventSelect = new FakeEl('select', { name: 'subevent', class: 'simple-subevent-choice', value: '10' });
subeventForm.appendChild(subeventSelect);
let subeventSubmits = 0;
subeventForm.requestSubmit = () => {
    const evt = dispatchDoc('submit', { target: subeventForm });
    if (!evt.defaultPrevented) subeventSubmits += 1;
};
const select2Triggers = [];
const subeventChangeHandlers = [];

let replacementHtml = '';
let pageForms = [dirtyForm, taskForm, asyncForm, subeventForm];

function makeJqEmpty() {
    const empty = {
        length: 0,
        is: () => false,
        attr: () => '',
        data: () => false,
        find: () => empty,
        filter: () => empty,
        first: () => empty,
        closest: () => empty,
        fadeOut: () => empty,
        on: () => empty,
        off: () => empty,
        bind: () => empty,
        click: () => empty,
        change: () => empty,
        each: () => empty,
        append: () => empty,
        appendTo: () => empty,
        text: () => empty,
        html: () => empty,
        show: () => empty,
        hide: () => empty,
        toggle: () => empty,
        addClass: () => empty,
        removeClass: () => empty,
        toggleClass: () => empty,
        prop: () => false,
        val: () => '',
        trigger: () => empty,
        formset: () => empty,
        collapse: () => empty,
        tooltip: () => empty,
        select2: () => empty,
        colorpicker: () => empty,
        qrcode: () => empty,
        ajaxError: () => empty,
        get: () => undefined,
    };
    return empty;
}

const makeSubSelectJq = () => ({
    length: 1,
    0: subeventSelect,
    each(fn) { fn.call(subeventSelect); return this; },
    closest: () => ({ length: 1, 0: subeventForm, get: () => subeventForm }),
    val(v) {
        if (v === undefined) return subeventSelect.value;
        subeventSelect.value = v;
        return this;
    },
    trigger(evName) { select2Triggers.push(evName); return this; },
    change(fn) { subeventChangeHandlers.push(fn); return this; },
});

const makeJq = (sel) => {
    if (typeof sel === 'function') {
        jqReadyCallbacks.push(sel);
        return;
    }
    if (sel === subeventSelect) return makeSubSelectJq();
    if (sel === 'body' || sel === '#page-wrapper') {
        return {
            length: sel === 'body' ? 1 : 0,
            on(evt, selector, fn) {
                if (typeof selector === 'string' && typeof fn === 'function') {
                    jqBodyHandlers.push({ evt, selector, fn });
                }
                return this;
            },
            data: () => false,
            html(newHtml) {
                if (newHtml === undefined) return '';
                replacementHtml = newHtml;
                asyncForm = new FakeEl('form', {
                    method: 'post',
                    id: 'invoice-form',
                    action: '/control/settings/',
                    'data-asynctask': '',
                });
                asyncCsrf = new FakeEl('input', { type: 'hidden', name: 'csrfmiddlewaretoken', value: 'tok2' });
                asyncTitle = new FakeEl('input', {
                    type: 'text',
                    name: 'title',
                    value: 'Invalid Title',
                    defaultValue: 'Invalid Title',
                });
                asyncForm.appendChild(asyncCsrf);
                asyncForm.appendChild(asyncTitle);
                pageForms = [dirtyForm, taskForm, asyncForm, subeventForm];
                return this;
            },
            find: (q) => {
                if (q === 'form') return Object.assign([asyncForm], { length: 1 });
                if (q === '.simple-subevent-choice') return makeSubSelectJq();
                return makeJqEmpty();
            },
            attr: () => '',
            addClass: () => makeJqEmpty(),
            removeClass: () => makeJqEmpty(),
            is: () => false,
        };
    }
    if (sel && sel.tagName === 'DIV' && sel.isFakeRoot) {
        return Object.assign(makeJqEmpty(), {
            find(q) {
                if (q === '.simple-subevent-choice') return makeSubSelectJq();
                return makeJqEmpty();
            },
        });
    }
    if (typeof sel === 'string' && sel.includes('<html')) {
        return {
            filter(q) {
                if (q === 'form' || q === '.alert-danger') return { length: 1 };
                if (q === '#page-wrapper') return { length: 0 };
                return { length: 0 };
            },
        };
    }
    if (sel && sel.tagName === 'FORM') {
        return {
            is: (q) => q === '[data-asynctask]' || q.startsWith('[') && sel.hasAttribute(q.slice(1, -1)),
            attr: (k) => sel.getAttribute(k),
            find: () => makeJqEmpty(),
            serialize: () => 'title=Invalid+Title',
        };
    }
    return makeJqEmpty();
};
makeJq.ajax = () => {};
makeJq.trim = (s) => (s || '').trim();
makeJq.fn = {};

globalThis.$ = makeJq;
globalThis.jQuery = makeJq;
globalThis.location = { href: 'http://testserver/control/settings/' };
globalThis.gettext = (s) => s;
globalThis.ngettext = (_s, p) => p;
globalThis.history = { replaceState() {}, pushState() {} };
globalThis.moment = { locale() {} };
globalThis.questions_toggle_dependent = () => {};
globalThis.setup_collapsible_details = () => {};
globalThis.alert = () => {};
globalThis.window = {
    location: globalThis.location,
    addEventListener() {},
    setTimeout,
    clearTimeout,
    showConfirmDialog(opts) {
        modalCalls.push(opts);
        return Promise.resolve(nextModalResult);
    },
};
globalThis.document = {
    readyState: 'complete',
    documentElement: { dataset: {} },
    location: globalThis.location,
    addEventListener(t, fn, cap) {
        docListeners[t] = docListeners[t] || [];
        docListeners[t].push({ fn, cap: Boolean(cap) });
    },
    removeEventListener() {},
    dispatchEvent() { return true; },
    querySelectorAll(sel) {
        if (sel === 'form') return pageForms;
        if (sel === '.task-checkbox') return [taskCheckbox];
        return [];
    },
    querySelector: () => null,
    getElementById: () => null,
};
globalThis.CustomEvent = class {
    constructor(type) { this.type = type; }
};
globalThis.lightbox = { init() {} };

const mod = await import(pathToFileURL(unsavedPath).href);
await new Promise((resolve) => setTimeout(resolve, 0));

vm.runInThisContext(fs.readFileSync(taskMgmtPath, 'utf8'), { filename: taskMgmtPath });
docListeners.DOMContentLoaded.forEach((e) => e.fn());

vm.runInThisContext(fs.readFileSync(baseAsynctaskPath, 'utf8'), { filename: baseAsynctaskPath });
vm.runInThisContext(fs.readFileSync(mainPath, 'utf8'), { filename: mainPath });
jqReadyCallbacks.forEach((cb) => cb());

// Item 4a: task_management restores checkbox on unsavedchanges:stay.
dirtyInput.value = 'Edited';
dispatchDoc('input', { target: dirtyInput, isTrusted: true });
assert.equal(mod.isDirty(dirtyForm), true);
taskCheckbox.checked = false;
taskCheckbox.dispatchEvent({ type: 'change', target: taskCheckbox });
await new Promise((resolve) => setTimeout(resolve, 0));
assert.equal(modalCalls.length, 1);
assert.equal(taskCheckbox.disabled, false, 'unsavedchanges:stay re-enables task checkbox');
assert.equal(taskCheckbox.checked, true, 'unsavedchanges:stay restores task checkbox checked state');

// Item 4b: task_management restores checkbox when form validation blocks requestSubmit.
taskFormValid = false;
taskCheckbox.checked = false;
taskCheckbox.dispatchEvent({ type: 'change', target: taskCheckbox });
assert.equal(taskCheckbox.disabled, false, 'blocked validation re-enables task checkbox');
assert.equal(taskCheckbox.checked, true, 'blocked validation restores task checkbox checked state');

// Item 8: .simple-subevent-choice reverts on unsavedchanges:stay and triggers change.select2.
subeventSelect.value = '20';
assert.equal(subeventChangeHandlers.length, 1);
subeventChangeHandlers[0].call(subeventSelect);
await new Promise((resolve) => setTimeout(resolve, 0));
assert.equal(modalCalls.length, 2);
assert.equal(subeventSubmits, 0);
assert.equal(subeventSelect.value, '10', 'simple-subevent-choice reverts value on unsavedchanges:stay');
assert.deepEqual(select2Triggers, ['change.select2']);

// Item 7: asynctask validation error restores saved baseline ('Saved Title'), not submitted ('Invalid Title').
const origTitleBeforeSubmit = asyncTitle.value;
assert.equal(origTitleBeforeSubmit, 'Saved Title');
asyncTitle.value = 'Invalid Title';
dispatchDoc('input', { target: asyncTitle, isTrusted: true });
assert.equal(mod.isDirty(asyncForm), true);

const asyncSubmitHandler = jqBodyHandlers.find((h) => h.evt === 'submit' && h.selector === 'form[data-asynctask]');
assert.ok(asyncSubmitHandler);
asyncSubmitHandler.fn.call(asyncForm, { preventDefault() {} });
const bodyPayload =
    '<!DOCTYPE html><html><body><form id="invoice-form">' +
    '<div class="alert-danger">err</div></form></body></html>';
globalThis.async_task_error({ responseText: bodyPayload, status: 400 }, 'error');
assert.ok(replacementHtml.includes('invoice-form'));
assert.equal(mod.isDirty(asyncForm), true, 'new form after validation failure stays dirty against saved baseline');

asyncTitle.value = 'Saved Title';
dispatchDoc('input', { target: asyncTitle, isTrusted: true });
assert.equal(mod.isDirty(asyncForm), false, 'reverting back to saved baseline returns clean even with rotated CSRF');
"""
    result = subprocess.run(
        [
            node,
            '--input-type=module',
            '-e',
            node_script,
            str(REPO_APP_DIR / 'eventyay/static/common/js/unsavedChanges.js'),
            str(REPO_APP_DIR / 'eventyay/static/task_management/js/task_management.js'),
            str(REPO_APP_DIR / 'eventyay/static/pretixbase/js/asynctask.js'),
            str(REPO_APP_DIR / 'eventyay/static/pretixcontrol/js/ui/main.js'),
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, f'{result.stdout}\n{result.stderr}'
