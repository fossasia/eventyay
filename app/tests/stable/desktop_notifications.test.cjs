const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const path = require('node:path');
const {test} = require('node:test');
const vm = require('node:vm');

const root = path.resolve(__dirname, '../../eventyay');
const pageSource = readFileSync(path.join(root, 'static/eventyay-common/js/desktop-notifications.js'), 'utf8');
const storeSource = readFileSync(path.join(root, 'webapp/video/src/store/notifications.js'), 'utf8')
  .replace(/^import .+$/gm, '')
  .replace('export default', 'globalThis.store =');

function browser({permission = 'granted', supported = true, settings = null, failStorage = false} = {}) {
  const elements = new Map();
  const events = {};
  const delivered = [];
  const errors = [];
  let permissionRequests = 0;
  const element = (id) => {
    if (!elements.has(id)) elements.set(id, {
      hidden: true, checked: false, disabled: false, events: {},
      addEventListener(name, callback) { this.events[name] = callback; },
    });
    return elements.get(id);
  };
  const storage = {
    notificationSettings: settings,
    getItem(key) { return this[key]; },
    setItem(key, value) {
      if (failStorage) throw new Error('Storage is blocked');
      this[key] = value;
    },
  };
  class Notification {
    static permission = permission;
    static requestPermission(callback) {
      permissionRequests++;
      this.permission = 'granted';
      callback('granted');
      return Promise.resolve('granted');
    }
    constructor(title) { delivered.push(title); }
  }
  const globals = {
    localStorage: storage,
    document: {getElementById: element, hasFocus: () => false},
    window: {isSecureContext: true, addEventListener(name, callback) { events[name] = callback; }},
    console: {error: (...args) => errors.push(args)},
  };
  if (supported) globals.Notification = Notification;
  vm.runInNewContext(pageSource, globals);
  return {
    element, storage, events, delivered, errors, globals, Notification,
    get permissionRequests() { return permissionRequests; },
    save() { element('desktop-notifications-form').events.submit({preventDefault() {}}); },
  };
}

test('existing preferences load and changes persist using the shared key', () => {
  const page = browser({settings: '{"notify":false,"playSounds":true}'});
  assert.equal(page.element('notifications-notify').checked, false);
  assert.equal(page.element('notifications-sounds').checked, true);
  assert.equal(page.element('notifications-sounds').disabled, true);
  page.element('notifications-notify').checked = true;
  page.save();
  assert.deepEqual(JSON.parse(page.storage.notificationSettings), {notify: true, playSounds: true});
  assert.equal(page.element('notifications-saved').hidden, false);
  assert.equal(page.permissionRequests, 0);
});

test('permission is requested once, only after clicking the enable button', async () => {
  const page = browser({permission: 'default'});
  assert.equal(page.permissionRequests, 0);
  assert.equal(page.element('notifications-save').disabled, true);
  assert.equal(page.element('notifications-permission-prompt').hidden, false);
  await page.element('notifications-permission').events.click();
  assert.equal(page.permissionRequests, 1);
  assert.equal(page.element('notifications-save').disabled, false);
  assert.equal(page.element('notifications-permission-prompt').hidden, true);
});

test('blocked and unsupported browsers show guidance without requesting permission', () => {
  for (const options of [{permission: 'denied'}, {supported: false}]) {
    const page = browser(options);
    assert.equal(page.element(options.supported === false ? 'notifications-unsupported' : 'notifications-denied').hidden, false);
    assert.equal(page.element('notifications-save').disabled, true);
    assert.equal(page.element('notifications-permission-prompt').hidden, true);
    page.save();
    assert.equal(page.storage.notificationSettings, null);
    assert.equal(page.permissionRequests, 0);
  }
});

test('callback-only browsers can grant permission', async () => {
  const page = browser({permission: 'default'});
  page.Notification.requestPermission = (callback) => {
    page.Notification.permission = 'granted';
    callback('granted');
  };
  await page.element('notifications-permission').events.click();
  assert.equal(page.element('notifications-save').disabled, false);
});

test('permission request failures are shown and the button can be retried', async () => {
  const page = browser({permission: 'default'});
  page.Notification.requestPermission = () => Promise.reject(new Error('Permission request failed'));
  await page.element('notifications-permission').events.click();
  assert.equal(page.element('notifications-error').hidden, false);
  assert.equal(page.element('notifications-permission').disabled, false);
  assert.equal(page.errors.length, 1);
});

test('malformed storage recovers and storage failures do not report success', () => {
  const page = browser({settings: '{bad json', failStorage: true});
  assert.equal(page.element('notifications-notify').checked, true);
  page.save();
  assert.equal(page.element('notifications-error').hidden, false);
  assert.equal(page.element('notifications-saved').hidden, true);
  assert.equal(page.errors.length, 2);
});

test('permission changes and settings from another tab are reflected', () => {
  const page = browser();
  page.Notification.permission = 'denied';
  page.events.focus();
  assert.equal(page.element('notifications-notify').disabled, true);
  page.storage.notificationSettings = '{"notify":false,"playSounds":true}';
  page.events.storage({key: 'notificationSettings'});
  assert.equal(page.element('notifications-notify').checked, false);
  assert.equal(page.element('notifications-sounds').checked, true);
});

test('running events refresh central preferences before sending desktop notifications', async () => {
  const page = browser({settings: '{"notify":true,"playSounds":false}'});
  const stores = [vm.createContext({...page.globals}), vm.createContext({...page.globals})].map((context) => {
    vm.runInContext(storeSource, context);
    const store = context.store;
    const ctx = {state: store.state, getters: {}};
    Object.defineProperty(ctx.getters, 'shouldNotify', {get: () => store.getters.shouldNotify(ctx.state)});
    ctx.dispatch = (name) => store.actions[name](ctx);
    return {store, ctx};
  });
  page.element('notifications-notify').checked = false;
  page.save();
  for (const {store, ctx} of stores) {
    await store.actions.createDesktopNotification(ctx, {title: 'Disabled'});
    assert.equal(ctx.state.settings.notify, false);
  }
  assert.equal(page.delivered.length, 0);
  page.element('notifications-notify').checked = true;
  page.save();
  for (const {store, ctx} of stores) {
    await store.actions.createDesktopNotification(ctx, {title: 'Enabled'});
  }
  assert.deepEqual(page.delivered, ['Enabled', 'Enabled']);
});
