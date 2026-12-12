import test, { beforeEach } from 'node:test'
import assert from 'node:assert/strict'
import {
	getSavedSidebarCollapsed,
	getSidebarArea,
	loadSavedSidebarState,
	resolveSidebarCollapsed,
	saveSidebarCollapsed,
	toggleSidebarCollapsed
} from './sidebarState.js'

let store

function useStorage(storage) {
	Object.defineProperty(globalThis, 'localStorage', { value: storage, configurable: true, writable: true })
}

beforeEach(() => {
	store = new Map()
	useStorage({
		getItem: key => (store.has(key) ? store.get(key) : null),
		setItem: (key, value) => store.set(key, String(value))
	})
})

test('organizer state uses the key shared with Home, Tickets and Talks', () => {
	assert.equal(getSavedSidebarCollapsed('organizer'), null)
	store.set('sidebar-minimized', 'true')
	assert.equal(getSavedSidebarCollapsed('organizer'), true)
	store.set('sidebar-minimized', 'false')
	assert.equal(getSavedSidebarCollapsed('organizer'), false)

	saveSidebarCollapsed('organizer', true)
	assert.equal(store.get('sidebar-minimized'), 'true')
	saveSidebarCollapsed('organizer', false)
	assert.equal(store.get('sidebar-minimized'), 'false')
})

test('attendee state keeps its own key and values', () => {
	assert.equal(getSavedSidebarCollapsed('attendee'), null)
	store.set('sidebarCollapsed', '1')
	assert.equal(getSavedSidebarCollapsed('attendee'), true)
	store.set('sidebarCollapsed', '')
	assert.equal(getSavedSidebarCollapsed('attendee'), false)

	saveSidebarCollapsed('attendee', true)
	assert.equal(store.get('sidebarCollapsed'), '1')
	assert.equal(store.has('sidebar-minimized'), false)
})

test('without a saved choice organizer pages start collapsed and attendee pages expanded', () => {
	assert.equal(resolveSidebarCollapsed('organizer', null), true)
	assert.equal(resolveSidebarCollapsed('attendee', null), false)
	assert.equal(resolveSidebarCollapsed('organizer', false), false)
	assert.equal(resolveSidebarCollapsed('attendee', true), true)
})

test('storage failures fall back to the default and are logged', (t) => {
	const warn = t.mock.method(console, 'warn', () => {})
	useStorage({
		getItem: () => { throw new Error('denied') },
		setItem: () => { throw new Error('denied') }
	})

	assert.equal(getSavedSidebarCollapsed('organizer'), null)
	assert.doesNotThrow(() => saveSidebarCollapsed('organizer', true))
	assert.equal(warn.mock.callCount(), 2)
})

// What App.vue shows for the current route, from the state it loaded at startup.
function shownState(saved, isOrganizerRoute) {
	const area = getSidebarArea(isOrganizerRoute)
	return resolveSidebarCollapsed(area, saved[area])
}

test('the Video organizer area shows the state saved by Home, Tickets or Talks', () => {
	store.set('sidebar-minimized', 'false')
	assert.equal(shownState(loadSavedSidebarState(), true), false)

	store.set('sidebar-minimized', 'true')
	assert.equal(shownState(loadSavedSidebarState(), true), true)
})

test('toggling in the Video organizer area is what the other organizer pages load next', () => {
	store.set('sidebar-minimized', 'false')
	const saved = loadSavedSidebarState()

	assert.equal(toggleSidebarCollapsed(saved, getSidebarArea(true)), true)
	assert.equal(shownState(saved, true), true)
	assert.equal(store.get('sidebar-minimized'), 'true')

	assert.equal(toggleSidebarCollapsed(saved, getSidebarArea(true)), false)
	assert.equal(store.get('sidebar-minimized'), 'false')
	assert.equal(store.has('sidebarCollapsed'), false)
})

test('the attendee rooms list keeps its own state next to the organizer one', () => {
	store.set('sidebar-minimized', 'true')
	const saved = loadSavedSidebarState()

	assert.equal(shownState(saved, false), false)
	assert.equal(toggleSidebarCollapsed(saved, getSidebarArea(false)), true)
	assert.equal(store.get('sidebarCollapsed'), '1')
	assert.equal(store.get('sidebar-minimized'), 'true')
	assert.equal(shownState(saved, true), true)
})
