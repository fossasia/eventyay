import { beforeEach, test } from 'node:test'
import assert from 'node:assert/strict'

globalThis.localStorage = Object.create({ setItem(key, value) { this[key] = value } })
const { default: store } = await import('./announcement.js')

const rootState = { now: new Date(), world: { title: 'Demo', live_features: { announcements: true } } }
let state

function announce(...ids) {
	return ids.map(id => ({ id, text: id, state: 'active', show_until: null }))
}

function visible() {
	const announcements = store.getters.announcements(state, {}, rootState)
	return store.getters.visibleAnnouncements(state, { announcements }, rootState).map(a => a.id)
}

beforeEach(() => {
	delete localStorage.dismissedAnnouncements
	delete localStorage.knownAnnouncements
	globalThis.document = { hasFocus: () => false }
	state = { rawAnnouncements: [], dismissedAnnouncements: [] }
	store.mutations.setAnnouncements(state, announce('five', 'four', 'three', 'two', 'one'))
})

test('shows three announcements and the next one when one is dismissed', () => {
	assert.deepEqual(visible(), ['five', 'four', 'three'])
	store.actions.dismissAnnouncement({ state }, { id: 'four' })
	assert.deepEqual(visible(), ['five', 'three', 'two'])
})

test('shows a newly activated announcement first', async() => {
	await store.actions['api::announcement.created_or_updated']({ state }, announce('six')[0])
	assert.deepEqual(visible(), ['six', 'five', 'four'])
})

test('keeps what a public event page dismissed in another tab', () => {
	localStorage.dismissedAnnouncements = JSON.stringify(['five'])
	store.actions.dismissAnnouncement({ state }, { id: 'four' })
	assert.deepEqual(JSON.parse(localStorage.dismissedAnnouncements).sort(), ['five', 'four'])
	assert.deepEqual(visible(), ['three', 'two', 'one'])
})

async function activateInTab({ focused, notify = true }) {
	const sent = []
	const context = {
		state,
		rootState,
		dispatch: (type, payload) => type === 'notifyAboutNew'
			? store.actions.notifyAboutNew(context, payload)
			: sent.push(payload)
	}
	globalThis.document = { hasFocus: () => focused }
	globalThis.setTimeout = (callback) => callback()
	const [announcement] = announce('six')
	await store.actions['api::announcement.created_or_updated'](context, { ...announcement, notify })
	return sent
}

test('several open tabs create one browser notification', async() => {
	assert.deepEqual(await activateInTab({ focused: false }), [{ title: 'Demo', body: 'six', tag: 'announcement-six' }])
	assert.deepEqual(await activateInTab({ focused: false }), [])
	assert.equal(state.rawAnnouncements[0].notify, undefined)
})

test('no notification from a second tab when the attendee looks at the first one', async() => {
	await activateInTab({ focused: true })
	assert.deepEqual(await activateInTab({ focused: false }), [])
})

test('no notification for an announcement that was read when the video area opened', async() => {
	globalThis.document = { hasFocus: () => true }
	store.mutations.setAnnouncements(state, announce('six'))
	assert.deepEqual(await activateInTab({ focused: false }), [])
})

test('no notification when the server does not ask for one', async() => {
	assert.deepEqual(await activateInTab({ focused: false, notify: false }), [])
	assert.deepEqual(visible(), ['six', 'five', 'four'])
})
