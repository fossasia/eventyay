import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import { setImmediate } from 'node:timers/promises'
import { compileFunction } from 'node:vm'

// Exercise the component's setup and tab watcher without a DOM, as in UserSelect.test.js.
const source = readFileSync(new URL('../views/admin/InterpretationRooms.vue', import.meta.url), 'utf8')
const script = source.match(/<script setup>([\s\S]*?)<\/script>/)[1].replace(/^import .*$/gm, '')

function mountRooms(list, status, store = { state: { connected: true } }) {
	const props = { active: true }
	let mounted
	let update
	const bindings = {
		defineProps: () => props,
		useStore: () => store,
		ref: value => ({ value }),
		computed: getter => getter,
		onBeforeUnmount: () => {},
		onMounted: handler => { mounted = handler },
		watch: (get, handler) => { update = () => handler(get()) },
		localize: name => name,
		interpretationRouting: () => ({ organizer: 'org', event: 'event' }),
		interpretationApiUrl: () => '/sync',
		interpretationAuthHeaders: () => ({}),
		api: { call: list },
		fetch: status,
		console: { error: () => {} }
	}
	const setup = compileFunction(script + '\nreturn { rooms, refreshFailed, acting, runAction }', Object.keys(bindings))
	const state = setup(...Object.values(bindings))
	mounted()
	return {
		...state,
		async switchTab(active) {
			props.active = active
			update()
			await setImmediate()
		}
	}
}

test('returning from Services reloads rooms and preserves known statuses during an outage', async () => {
	let listed = [{ id: 1, name: 'Stage' }]
	let reply = { rooms: { 1: { languages: ['German'], status_key: 'running', can_sync: true } } }
	const panel = mountRooms(() => listed, () => Response.json(reply, { status: reply ? 200 : 503 }))
	await panel.switchTab(false)
	listed = [...listed, { id: 2, name: 'Workshop' }]
	reply = null
	await panel.switchTab(true)
	assert.equal(panel.refreshFailed.value, true)
	assert.deepEqual(panel.rooms.value.map(room => room.name), ['Stage', 'Workshop'])
	assert.deepEqual(panel.rooms.value[0].languages, ['German'])
	assert.equal(panel.rooms.value[0].can_sync, true)
	assert.equal(panel.rooms.value[0].status_key, 'running')
	await panel.switchTab(false)
	reply = { rooms: {} }
	await panel.switchTab(true)
	assert.equal(panel.refreshFailed.value, false)
	assert.equal(panel.rooms.value[0].status_key, 'not-configured')
})

test('a slow response from a previous visit cannot overwrite the latest rooms', async () => {
	let finish
	let reply = new Promise(resolve => { finish = resolve })
	const panel = mountRooms(() => [{ id: 1, name: 'Stage' }], () => reply)
	await panel.switchTab(false)
	reply = Response.json({ rooms: { 1: { languages: ['French'] } } })
	await panel.switchTab(true)
	finish(Response.json({ rooms: {} }))
	await setImmediate()
	assert.deepEqual(panel.rooms.value[0].languages, ['French'])
})

test('Sync and a tab refresh finish together when the socket reconnects', async () => {
	const watchers = new Set()
	const store = {
		state: { connected: true },
		watch(get, handler) {
			watchers.add(handler)
			return () => watchers.delete(handler)
		}
	}
	let finish
	let lists = 0
	const sync = new Promise(resolve => { finish = resolve })
	const panel = mountRooms(
		() => [{ id: 1, name: 'Stage ' + ++lists }],
		url => url === '/sync' ? sync : Response.json({ rooms: {} }),
		store
	)
	await panel.switchTab(false)
	const action = panel.runAction(panel.rooms.value[0], 'sync')
	store.state.connected = false
	await panel.switchTab(true)
	finish(Response.json({}))
	await setImmediate()
	assert.equal(panel.acting.value, true)
	store.state.connected = true
	for (const notify of watchers) notify(true)
	await setImmediate()
	assert.equal(panel.acting.value, false)
	assert.equal(watchers.size, 0)
	assert.equal(lists, 2)
	await action
})
