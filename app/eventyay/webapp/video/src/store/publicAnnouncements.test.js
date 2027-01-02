// Tests static/common/js/announcements.js of the public event pages. They are here because CI runs the tests of
// this folder, and because that script shares its localStorage keys with announcement.js.
import { beforeEach, test } from 'node:test'
import assert from 'node:assert/strict'

class Item {
	hidden = false
	dataset = {}
	message = {}
	button = { addEventListener() {} }

	querySelector(selector) {
		return selector === 'button' ? this.button : this.message
	}

	remove() {
		this.parent.items = this.parent.items.filter(item => item !== this)
	}
}

// Only the parts of the DOM that the script uses.
globalThis.HTMLElement = class {
	dataset = { pollUrl: '/demo/announcements/', eventName: 'Demo' }
	items = []

	querySelectorAll(selector) {
		return selector === 'button' ? this.items.map(item => item.button) : [...this.items]
	}

	querySelector(selector) {
		if (selector === 'template') return { content: { firstElementChild: { cloneNode: () => new Item() } } }
		return this.items.find(item => selector === `[data-announcement-id="${item.dataset.announcementId}"]`) ?? null
	}

	prepend(item) {
		item.parent = this
		this.items = [item, ...this.items.filter(other => other !== item)]
	}
}
globalThis.location = { href: 'https://example.org/demo/', origin: 'https://example.org' }
globalThis.localStorage = {
	getItem(key) { return this[key] ?? null },
	setItem(key, value) { this[key] = value }
}
globalThis.window = Object.assign(new EventTarget(), { focus() {} })
globalThis.Notification = window.Notification = class extends EventTarget {
	constructor(title, { body }) {
		super()
		this.body = body
		notifications.push(this)
	}

	close() {}
}
let EventAnnouncements
globalThis.customElements = { define: (name, element) => { EventAnnouncements = element } }
await import('../../../../static/common/js/announcements.js')

let notifications, active, requests, poll, page
let count = 0

// The script remembers ids for the whole page, so every test uses new ones.
function announce(text) {
	return { id: `id-${count += 1}`, text }
}

const settle = () => new Promise(resolve => setImmediate(resolve))

async function focusPage() {
	document.hasFocus = () => true
	window.dispatchEvent(new Event('focus'))
	await settle()
}

async function pollInBackground() {
	document.hasFocus = () => false
	poll()
	await settle()
}

const visible = () => page.items.filter(item => !item.hidden).map(item => item.message.textContent)
const notified = () => notifications.map(notification => notification.body)

beforeEach(() => {
	page?.disconnectedCallback()
	notifications = []
	active = []
	requests = 0
	delete localStorage.notificationSettings
	Notification.permission = 'granted'
	globalThis.document = { hasFocus: () => false }
	globalThis.setInterval = (callback) => { poll = callback }
	globalThis.clearInterval = () => {}
	globalThis.fetch = async() => {
		requests += 1
		return { ok: true, json: async() => ({ announcements: active && [...active] }) }
	}
	page = new EventAnnouncements()
	page.connectedCallback()
})

test('a page in the background shows a new announcement and notifies once', async() => {
	active = [announce('Keynote')]
	await pollInBackground()
	await pollInBackground()
	assert.deepEqual(visible(), ['Keynote'])
	assert.deepEqual(notified(), ['Keynote'])
})

test('a page that gets the focus shows a new announcement without a notification', async() => {
	active = [announce('Keynote')]
	await focusPage()
	await pollInBackground()
	assert.deepEqual(visible(), ['Keynote'])
	assert.deepEqual(notified(), [])
})

for (const [name, turnOff] of Object.entries({
	'without the browser permission': () => { Notification.permission = 'denied' },
	'with notifications turned off': () => { localStorage.notificationSettings = '{"notify": false}' },
})) {
	test(`${name} the page only checks when it gets the focus`, async() => {
		turnOff()
		active = [announce('Keynote')]
		await pollInBackground()
		assert.equal(requests, 0)
		await focusPage()
		assert.deepEqual(visible(), ['Keynote'])
		assert.deepEqual(notified(), [])
	})
}

test('an announcement that is over goes away', async() => {
	const [keynote, lunch] = [announce('Keynote'), announce('Lunch')]
	active = [keynote, lunch]
	await focusPage()
	active = [lunch]
	await focusPage()
	assert.deepEqual(visible(), ['Lunch'])
	active = []
	await focusPage()
	assert.deepEqual(visible(), [])
	assert.equal(page.hidden, true)
})

test('the page keeps its announcements when the server may not notify the user anymore', async() => {
	active = [announce('Keynote')]
	await focusPage()
	active = null
	await focusPage()
	assert.deepEqual(visible(), ['Keynote'])
})

test('a click on the notification shows an announcement that the limit hides', async() => {
	active = ['four', 'three', 'two', 'one'].map(announce)
	await pollInBackground()
	assert.deepEqual(notified(), ['one', 'two', 'three', 'four'])
	assert.deepEqual(visible(), ['four', 'three', 'two'])
	notifications[0].dispatchEvent(new Event('click'))
	assert.deepEqual(visible(), ['one', 'four', 'three'])
})

test('a page that is gone does not check anymore', async() => {
	page.disconnectedCallback()
	await focusPage()
	assert.equal(requests, 0)
})
