import { beforeEach, test } from 'node:test'
import assert from 'node:assert/strict'

globalThis.localStorage = Object.create({ setItem(key, value) { this[key] = value } })
const { default: store } = await import('./announcement.js')

const rootState = { now: new Date(), world: { live_features: { announcements: true } } }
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
