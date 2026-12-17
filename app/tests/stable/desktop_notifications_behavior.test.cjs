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

function browser({permission = 'granted', supported = true, settings = null, storage = null, failStorage = false, iconMode = 'pending', failSound = false} = {}) {
	const elements = new Map();
	const events = {};
	const delivered = [];
	const played = [];
	const errors = [];
	let permissionRequests = 0;
	let pendingImage = null;
	const element = (id) => {
		if (!elements.has(id)) elements.set(id, {
			hidden: true,
			checked: false,
			disabled: false,
			events: {},
			addEventListener(name, callback) { this.events[name] = callback; },
		});
		return elements.get(id);
	};
	const box = storage || {
		notificationSettings: settings,
		getItem(key) {
			if (failStorage) throw new Error('Storage is blocked');
			return this[key] ?? null;
		},
		setItem(key, value) {
			if (failStorage) throw new Error('Storage is blocked');
			this[key] = value;
		},
	};
	class Notification {
		static permission = permission;
		static requestPermission(callback) {
			permissionRequests += 1;
			this.permission = 'granted';
			if (callback) callback('granted');
			return Promise.resolve('granted');
		}
		constructor(title, options = {}) {
			this.title = title;
			delivered.push({title, body: options.body, icon: options.icon, tag: options.tag});
		}
	}
	class Audio {
		constructor(src) {
			this.src = src;
			played.push(this);
		}
		play() {
			if (failSound) throw new Error('Sound is blocked');
			return Promise.resolve();
		}
	}
	const globals = {
		localStorage: box,
		Audio,
		config: {basePath: '/org/demo/video'},
		theme: {identicons: {style: 'identicon'}},
		renderIdenticonUrl: () => 'identicon://user',
		document: {
			hasFocus: () => false,
			hidden: false,
			getElementById: element,
			createElement(tag) {
				if (tag === 'img') {
					const img = {complete: false, naturalWidth: 0};
					Object.defineProperty(img, 'src', {
						set() {
							pendingImage = img;
							if (iconMode === 'cached') {
								img.complete = true;
								img.naturalWidth = 8;
							} else if (iconMode === 'error') {
								img.complete = true;
								img.naturalWidth = 0;
							}
						},
					});
					return img;
				}
				return {
					getContext: () => ({drawImage() {}}),
					toDataURL: () => 'data:image/png;base64,icon',
				};
			},
		},
		window: {
			isSecureContext: true,
			focus() {},
			addEventListener(name, callback) { events[name] = callback; },
		},
		console: {error: (...args) => errors.push(args)},
	};
	if (supported) globals.Notification = Notification;
	vm.runInNewContext(pageSource, globals);
	return {
		element, storage: box, events, delivered, played, errors, globals, Notification,
		get permissionRequests() { return permissionRequests; },
		get pendingImage() { return pendingImage; },
		save() { element('desktop-notifications-form').events.submit({preventDefault() {}}); },
	};
}

function openStore(page, extra = {}) {
	const context = vm.createContext({...page.globals, ...extra});
	vm.runInContext(storeSource, context);
	const store = context.store;
	const ctx = {state: store.state, getters: {}};
	Object.defineProperty(ctx.getters, 'shouldNotify', {
		get: () => store.getters.shouldNotify(ctx.state),
	});
	ctx.dispatch = (name) => store.actions[name](ctx);
	return {store, ctx};
}

async function flushUntil(predicate) {
	for (let attempt = 0; attempt < 8 && !predicate(); attempt += 1) {
		await new Promise((resolve) => setImmediate(resolve));
	}
}

test('existing preferences load and a changed checkbox is what gets stored', () => {
	const page = browser({settings: '{"notify":false,"playSounds":true}'});
	assert.equal(page.element('notifications-notify').checked, false);
	assert.equal(page.element('notifications-sounds').checked, true);
	assert.equal(page.element('notifications-sounds').disabled, true);
	page.element('notifications-notify').checked = true;
	page.element('desktop-notifications-form').events.change();
	assert.equal(page.element('notifications-sounds').disabled, false);
	page.save();
	assert.deepEqual(JSON.parse(page.storage.notificationSettings), {notify: true, playSounds: true});
	assert.equal(page.element('notifications-saved').hidden, false);
	assert.equal(page.permissionRequests, 0);
});

test('an opt-out can be saved before permission is granted or after it is blocked', () => {
	for (const options of [{permission: 'default'}, {permission: 'denied'}, {supported: false}]) {
		const page = browser(options);
		assert.equal(page.permissionRequests, 0);
		assert.equal(page.element('notifications-notify').disabled, false);
		assert.equal(page.element('notifications-save').disabled, false);
		if (options.supported === false) {
			assert.equal(page.element('notifications-unsupported').hidden, false);
		}
		if (options.permission === 'denied') {
			assert.equal(page.element('notifications-denied').hidden, false);
			assert.equal(page.element('notifications-permission-prompt').hidden, true);
		}
		if (options.permission === 'default') {
			assert.equal(page.element('notifications-permission-prompt').hidden, false);
		}
		page.element('notifications-notify').checked = false;
		page.save();
		assert.deepEqual(JSON.parse(page.storage.notificationSettings), {notify: false, playSounds: false});
		assert.equal(page.permissionRequests, 0);
	}
});

test('permission is requested once, only after clicking the enable button', async () => {
	const page = browser({permission: 'default'});
	assert.equal(page.permissionRequests, 0);
	await page.element('notifications-permission').events.click();
	assert.equal(page.permissionRequests, 1);
	assert.equal(page.element('notifications-permission-prompt').hidden, true);
});

test('callback-only browsers can grant permission', async () => {
	const page = browser({permission: 'default'});
	page.Notification.requestPermission = (callback) => {
		page.Notification.permission = 'granted';
		callback('granted');
	};
	await page.element('notifications-permission').events.click();
	assert.equal(page.element('notifications-permission-prompt').hidden, true);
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
	assert.ok(page.errors.length >= 1);
});

test('another tab can update the form, and a later save keeps that tab\'s other field', () => {
	const page = browser({settings: '{"notify":true,"playSounds":false}'});
	page.storage.notificationSettings = '{"notify":false,"playSounds":true}';
	page.events.storage({key: 'notificationSettings'});
	assert.equal(page.element('notifications-notify').checked, false);
	assert.equal(page.element('notifications-sounds').checked, true);
	page.save();
	assert.deepEqual(JSON.parse(page.storage.notificationSettings), {notify: false, playSounds: true});
});

test('two tabs save different checkboxes without erasing each other', () => {
	const shared = {
		notificationSettings: '{"notify":true,"playSounds":false}',
		getItem(key) { return this[key] ?? null; },
		setItem(key, value) { this[key] = value; },
	};
	const soundsTab = browser({storage: shared});
	const notifyTab = browser({storage: shared});
	soundsTab.element('notifications-sounds').checked = true;
	soundsTab.save();
	notifyTab.element('notifications-notify').checked = false;
	notifyTab.save();
	assert.deepEqual(JSON.parse(shared.notificationSettings), {notify: false, playSounds: true});
});

test('missing stored keys use the same defaults on the account page and in video', () => {
	const page = browser({settings: '{"playSounds":true}'});
	assert.equal(page.element('notifications-notify').checked, true);
	assert.equal(page.element('notifications-sounds').checked, true);
	const {ctx} = openStore(page);
	assert.equal(ctx.state.settings.notify, true);
	assert.equal(ctx.state.settings.playSounds, true);
});

test('chat and hand-raise notifications follow the saved account preference', async () => {
	const page = browser({settings: '{"notify":true,"playSounds":true}'});
	page.globals.window.eventyay = {basePath: '/acme/conf/video/'};
	const directMessage = openStore(page);
	const handRaise = openStore(page);
	page.element('notifications-notify').checked = false;
	page.save();
	await directMessage.store.actions.createDesktopNotification(directMessage.ctx, {
		title: 'Direct message',
		body: 'Hello',
		user: {profile: {avatar: {url: 'https://cdn.example/a.png'}}},
	});
	await handRaise.store.actions.createDesktopNotification(handRaise.ctx, {
		title: 'Hand raised',
		body: 'Ada raised their hand.',
		tag: 'januscall-hand-room-ada',
	});
	assert.equal(page.delivered.length, 0);
	assert.equal(page.played.length, 0);

	page.element('notifications-notify').checked = true;
	page.save();
	await directMessage.store.actions.createDesktopNotification(directMessage.ctx, {
		title: 'Direct message',
		body: 'Hello again',
		user: {profile: {avatar: {url: 'https://cdn.example/a.png'}}},
	});
	await handRaise.store.actions.createDesktopNotification(handRaise.ctx, {
		title: 'Hand raised',
		body: 'Ada raised their hand.',
		tag: 'januscall-hand-room-ada',
	});
	assert.deepEqual(page.delivered.map((item) => item.title), ['Direct message', 'Hand raised']);
	assert.equal(page.delivered[0].icon, 'https://cdn.example/a.png');
	assert.deepEqual(page.played.map((audio) => audio.src), [
		'/acme/conf/video/notify.wav',
		'/acme/conf/video/notify.wav',
	]);
});

test('a cached or broken identicon still produces the desktop notification', async () => {
	for (const iconMode of ['cached', 'error']) {
		const page = browser({settings: '{"notify":true,"playSounds":false}', iconMode});
		const {store, ctx} = openStore(page);
		await store.actions.createDesktopNotification(ctx, {
			title: 'Direct message',
			user: {id: 'ada'},
		});
		assert.deepEqual(page.delivered.map((item) => item.title), ['Direct message']);
		if (iconMode === 'cached') {
			assert.equal(page.delivered[0].icon, 'data:image/png;base64,icon');
		} else {
			assert.equal(page.delivered[0].icon, undefined);
		}
	}
});

test('a sound failure still leaves the desktop notification in place', async () => {
	const page = browser({settings: '{"notify":true,"playSounds":true}', failSound: true});
	const {store, ctx} = openStore(page);
	const shown = await store.actions.createDesktopNotification(ctx, {title: 'Direct message'});
	assert.equal(shown.title, 'Direct message');
	assert.deepEqual(page.delivered.map((item) => item.title), ['Direct message']);
	assert.equal(page.played.length, 1);
	assert.ok(page.errors.length >= 1);
});

test('opting out while an avatar is loading suppresses the notification', async () => {
	const page = browser({settings: '{"notify":true,"playSounds":true}'});
	const {store, ctx} = openStore(page);
	const pending = store.actions.createDesktopNotification(ctx, {
		title: 'Direct message',
		user: {id: 'ada'},
	});
	await flushUntil(() => page.pendingImage);
	assert.ok(page.pendingImage);
	page.storage.setItem('notificationSettings', JSON.stringify({notify: false, playSounds: true}));
	page.pendingImage.onload();
	await pending;
	assert.equal(page.delivered.length, 0);
	assert.equal(page.played.length, 0);
});

test('a focused video tab and a denied permission do not create a notification', async () => {
	const focused = browser({settings: '{"notify":true,"playSounds":false}'});
	focused.globals.document.hasFocus = () => true;
	const focusedStore = openStore(focused);
	await focusedStore.store.actions.createDesktopNotification(focusedStore.ctx, {title: 'Focused'});
	assert.equal(focused.delivered.length, 0);

	const denied = browser({permission: 'denied', settings: '{"notify":true,"playSounds":false}'});
	const deniedStore = openStore(denied);
	await deniedStore.store.actions.createDesktopNotification(deniedStore.ctx, {title: 'Denied'});
	assert.equal(denied.delivered.length, 0);
});

test('blocked storage while refreshing preferences still delivers from the last good settings', async () => {
	const page = browser({settings: '{"notify":true,"playSounds":false}'});
	const {store, ctx} = openStore(page);
	page.storage.getItem = () => {
		throw new Error('Storage is blocked');
	};
	await store.actions.createDesktopNotification(ctx, {title: 'Still on'});
	assert.deepEqual(page.delivered.map((item) => item.title), ['Still on']);
	assert.ok(page.errors.length >= 1);
});

test('direct Vite without injected config plays the sound from the dev-server root', async () => {
	const page = browser({settings: '{"notify":true,"playSounds":true}'});
	const {store, ctx} = openStore(page, {config: {basePath: '/video'}});
	await store.actions.createDesktopNotification(ctx, {title: 'Dev sound'});
	assert.deepEqual(page.played.map((audio) => audio.src), ['/notify.wav']);
});
