/**
 * Per-account caching of desktop notification settings.
 * Run: node --test src/store/notifications.test.js
 */
import test from 'node:test'
import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'

const storeSource = readFileSync(new URL('./notifications.js', import.meta.url), 'utf8')
	.replace(/^import .*$/gm, '')
	.replace('export default', 'return')
const accountSource = readFileSync(
	new URL('../../../../static/eventyay-common/js/desktop-notifications.js', import.meta.url),
	'utf8'
)

const ON = {notify: true, playSounds: false}
const OFF = {notify: false, playSounds: false}
const SOUND = {notify: true, playSounds: true}

function createBrowser(initial = {}) {
	const items = new Map(Object.entries(initial).map(([key, value]) => [key, JSON.stringify(value)]))
	const listeners = []
	const shown = []
	const browser = {failWrites: false, shown}
	const localStorage = {
		getItem: key => items.has(key) ? items.get(key) : null,
		setItem(key, value) {
			if (browser.failWrites) throw new Error('storage unavailable')
			items.set(key, String(value))
			for (const listener of listeners) listener({key})
		}
	}
	class Notification {
		static permission = 'granted'
		constructor(title) {
			shown.push(title)
		}
	}
	const quiet = {error() {}}

	browser.stored = key => JSON.parse(localStorage.getItem(key))

	browser.openVideo = (scope = '', settings = null) => {
		const window = {eventyay: {notificationScope: scope, notificationSettings: settings}}
		const document = {hidden: false, hasFocus: () => false}
		const module = new Function(
			'window', 'document', 'localStorage', 'Notification', 'console', 'config', 'theme', 'renderIdenticonUrl',
			storeSource
		)(window, document, localStorage, Notification, quiet, {}, {identicons: {}}, () => '')
		const state = module.state
		const getters = {}
		for (const [name, getter] of Object.entries(module.getters)) {
			Object.defineProperty(getters, name, {get: () => getter(state)})
		}
		const context = {state, getters, commit() {}, dispatch: (name, payload) => module.actions[name](context, payload)}
		return {
			state,
			dispatch: context.dispatch,
			// Mirrors the order used by store/index.js after joining.
			join(personaScope, personaSettings) {
				context.dispatch('setAccountScope', personaScope)
				if (personaSettings) context.dispatch('applyAccountSettings', personaSettings)
			},
			poll() {
				context.dispatch('pollExternals')
				return state.settings
			},
			notify: title => context.dispatch('createDesktopNotification', {title})
		}
	}

	browser.openAccountPage = (scope, saved = null) => {
		const elements = {}
		const element = id => elements[id] ??= {dataset: {}, checked: false, hidden: false, addEventListener() {}}
		element('desktop-notifications-form').dataset = {saved: String(!!saved), scope}
		element('notifications-notify').checked = (saved || ON).notify
		element('notifications-sounds').checked = (saved || ON).playSounds
		const window = {
			isSecureContext: true,
			addEventListener(type, listener) {
				if (type === 'storage') listeners.push(listener)
			}
		}
		new Function('window', 'document', 'localStorage', 'Notification', 'console', accountSource)(
			window, {getElementById: element}, localStorage, Notification, quiet
		)
		return () => ({
			notify: element('notifications-notify').checked,
			playSounds: element('notifications-sounds').checked
		})
	}
	return browser
}

test('another account cannot override the settings of an open video tab', async() => {
	const browser = createBrowser()
	const first = browser.openVideo('a', OFF)
	first.join('a', OFF)

	browser.openAccountPage('b', ON)
	browser.openVideo('b', ON).join('b', ON)

	assert.deepEqual(first.poll(), OFF)
	await first.notify('message')
	assert.deepEqual(browser.shown, [])
	assert.equal(browser.stored('notificationSettings'), null)
})

test('switching accounts in one browser keeps each preference', () => {
	const browser = createBrowser()
	browser.openAccountPage('a', OFF)
	browser.openAccountPage('b', SOUND)

	assert.deepEqual(browser.openVideo('a', OFF).poll(), OFF)
	assert.deepEqual(browser.openVideo('b', SOUND).poll(), SOUND)
	assert.deepEqual(browser.openVideo('c').poll(), ON)
	assert.deepEqual(browser.openAccountPage('c')(), ON)
	assert.deepEqual(browser.openVideo().poll(), ON)
})

test('tabs of the same account stay in sync', async() => {
	const browser = createBrowser()
	const linked = browser.openVideo('a', OFF)
	linked.join('a', OFF)
	const unlinked = browser.openVideo('a', OFF)
	const unsaved = browser.openVideo('b')
	const sameAccountPage = browser.openAccountPage('a', OFF)
	const otherAccountPage = browser.openAccountPage('b', OFF)

	browser.openAccountPage('a', ON)
	assert.deepEqual(linked.poll(), ON)
	assert.deepEqual(unlinked.poll(), ON)
	assert.deepEqual(sameAccountPage(), ON)
	assert.deepEqual(otherAccountPage(), OFF)
	await linked.notify('message')
	assert.deepEqual(browser.shown, ['message'])

	browser.openAccountPage('b', SOUND)
	assert.deepEqual(unsaved.poll(), SOUND)
})

test('a video session joined as another account uses that account', () => {
	const browser = createBrowser()
	const tab = browser.openVideo('b', ON)
	tab.join('a', OFF)
	assert.deepEqual(tab.poll(), OFF)
	assert.deepEqual(browser.stored('notificationSettings:a'), OFF)
	assert.deepEqual(browser.stored('notificationSettings:b'), ON)

	const unsaved = browser.openVideo('b', SOUND)
	unsaved.join('c')
	assert.deepEqual(unsaved.poll(), ON)
	assert.equal(browser.stored('notificationSettings:c'), null)
})

test('anonymous sessions and unsaved accounts keep the browser setting', () => {
	const browser = createBrowser({notificationSettings: OFF})
	assert.deepEqual(browser.openVideo().poll(), OFF)
	assert.deepEqual(browser.openVideo('a').poll(), OFF)
	assert.deepEqual(browser.openAccountPage('a')(), OFF)
	assert.deepEqual(browser.openVideo('b', ON).poll(), ON)
	assert.deepEqual(browser.stored('notificationSettings'), OFF)
	assert.deepEqual(createBrowser().openVideo().poll(), ON)
})

test('account settings hold when the cache cannot be written', () => {
	const browser = createBrowser({'notificationSettings:a': ON})
	browser.failWrites = true
	const tab = browser.openVideo('a', OFF)
	assert.deepEqual(tab.poll(), OFF)
	browser.failWrites = false
	assert.deepEqual(tab.poll(), OFF)
	assert.deepEqual(browser.stored('notificationSettings:a'), OFF)
})
