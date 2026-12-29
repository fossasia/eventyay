import assert from 'node:assert/strict'
import {registerHooks} from 'node:module'
import {beforeEach, test} from 'node:test'

// Load the actual Vuex actions under Node without starting the browser or a socket.
const stubs = {
	'lib/api': 'export default {_config: {}}; export function initApi() {}',
	'lib/timetravelMoment': 'export default Date',
	'lib/operationalLog': 'export function logOperational() {}',
	'lib/iframeConsentDomain': 'export function normalizeIframeConsentDomain(d) { return d }',
	'lib/interpretation-api': 'export function interpretationRouting() { return {organizer: 1, event: 2} }',
	i18n: 'export function persistLanguage() {} export function changeLanguage() {}',
}
const hooks = registerHooks({
	resolve(name, context, next) {
		if (['./announcement', './chat', './schedule', './notifications'].includes(name)) {
			return next('data:text/javascript,export default {}')
		}
		if (Object.hasOwn(stubs, name)) return next('data:text/javascript,' + encodeURIComponent(stubs[name]))
		if (['./poll', './question', './offlineInput', './streamPolling'].includes(name)) return next(name + '.js')
		return next(name)
	}
})
globalThis.localStorage = {getItem: () => null}
const {default: api} = await import('lib/api')
const {default: store} = await import('./index.js')
hooks.deregister()

const {state, dispatch} = store
const modules = [{type: 'poll'}, {type: 'question'}]
const A = {id: 1, modules}
const B = {id: 2, modules}
const change = room => dispatch('changeRoom', room)
const snapshot = () => [state.roomViewers, state.poll.polls, state.question.questions]

beforeEach(async () => {
	await change(null)
	state.connected = true
	state.roomFatalErrors = {}
	state.rooms = [{...A}, {...B}]
	api.call = async (name, {room}) => name === 'room.enter' ? {viewers: [room]} : [{id: room}]
})

function delayCalls(t, names) {
	const pending = {}
	const normal = api.call
	t.mock.method(api, 'call', (name, data) => {
		if (!names.includes(name) || pending[name]) return normal(name, data)
		pending[name] = Promise.withResolvers()
		return pending[name].promise
	})
	return pending
}

test('switch clears the previous room immediately and skips unavailable modules', async t => {
	await change(A)
	assert.deepEqual(snapshot(), [[1], [{id: 1}], [{id: 1}]])
	const pending = delayCalls(t, ['room.enter'])
	const entering = change({...B, modules: []})
	assert.deepEqual(snapshot(), [null, null, null])
	pending['room.enter'].resolve({})
	await entering
	assert.deepEqual(snapshot(), [[], null, null])
	assert.equal(api.call.mock.callCount(), 1)
})

for (const failure of [false, true]) {
	test(`A → B → A ignores first entry ${failure ? 'failure' : 'success'} and its follow-up calls`, async t => {
		const pending = delayCalls(t, ['room.enter'])
		const first = change(A)
		await change(B)
		await change(A)
		if (failure) pending['room.enter'].reject(new Error('timeout'))
		else pending['room.enter'].resolve({viewers: ['old']})
		await first
		assert.deepEqual(snapshot(), [[1], [{id: 1}], [{id: 1}]])
		assert.equal(api.call.mock.callCount(), 7)
	})
}

for (const [route, destination] of [['A → B', B], ['A → B → A', A], ['A → B → leave', null]]) {
	test(`pending lists cannot replace data after ${route}`, async t => {
		const pending = delayCalls(t, ['poll.list', 'question.list'])
		const first = change(A)
		await Promise.resolve()
		await change(B)
		if (destination !== B) await change(destination)
		pending['poll.list'].resolve([{id: 'old'}])
		pending['question.list'].resolve([{id: 'old'}])
		await first
		const id = destination?.id
		assert.deepEqual(snapshot(), id ? [[id], [{id}], [{id}]] : [null, null, null])
	})
}

test('leave or enter a blocked room while room.enter is pending', async t => {
	const pending = delayCalls(t, ['room.enter'])
	const first = change(A)
	await change(null)
	pending['room.enter'].resolve({viewers: ['old']})
	await first
	assert.deepEqual(snapshot(), [null, null, null])
	assert.equal(api.call.mock.callCount(), 1)
	await change(A)
	state.roomFatalErrors[B.id] = {code: 'server.fatal'}
	await change(B)
	assert.deepEqual(snapshot(), [null, null, null])
	assert.equal(state.roomFatalErrors[B.id].code, 'server.fatal')
})

test('a late submission cannot append a question to another room', async t => {
	await change(A)
	const pending = delayCalls(t, ['question.ask'])
	const sending = dispatch('question/submitQuestion', 'Hello')
	await change(B)
	pending['question.ask'].resolve({question: {id: 'old'}})
	await sending
	assert.deepEqual(state.question.questions, [{id: 2}])
})

test('entry failure still loads lists and an independent list failure stays empty', async t => {
	t.mock.method(console, 'warn', () => {})
	api.call = async name => {
		if (name === 'question.list') return [{id: 2}]
		throw Object.assign(new Error(name), {apiError: {code: 'protocol.denied', details: 'private'}})
	}
	await change(B)
	assert.deepEqual(snapshot(), [[], [], [{id: 2}]])
	assert.deepEqual(console.warn.mock.calls.map(call => call.arguments), [
		['Failed to enter room', B.id, 'protocol.denied'],
		['Failed to load polls for room', B.id, 'protocol.denied']
	])
})

test('stale list errors cannot clear current results or report a current failure', async t => {
	t.mock.method(console, 'warn', () => {})
	const pending = delayCalls(t, ['poll.list', 'question.list'])
	const first = change(A)
	await Promise.resolve()
	await change(B)
	for (const request of Object.values(pending)) request.reject(new Error('timeout'))
	await first
	assert.deepEqual(snapshot(), [[2], [{id: 2}], [{id: 2}]])
	assert.equal(console.warn.mock.callCount(), 0)
})

for (const type of ['poll', 'question']) {
	test(`${type} events require a loaded list and the correct room`, async () => {
		const send = (event, room) => {
			const payload = event === 'created_or_updated' ? {[type]: {id: 3, room_id: room}} : {room, id: 3}
			return dispatch(`${type}/api::${type}.${event}`, payload)
		}
		const list = () => state[type][type + 's']
		const entering = change(B)
		await send('created_or_updated', '2')
		await entering
		await send('created_or_updated', '1')
		assert.deepEqual(list(), [{id: 2}])
		await send('created_or_updated', '2')
		await send('pinned', '1')
		assert.equal(list()[1].is_pinned, undefined)
		await send('pinned', '2')
		await send('unpinned', '1')
		await send('deleted', '1')
		assert.equal(list()[1].is_pinned, true)
		await send('unpinned', '2')
		assert.equal(list()[1].is_pinned, false)
		await send('deleted', '2')
		assert.equal(list().length, 1)
	})
}

test('viewer broadcasts from background rooms cannot add or remove viewers', async () => {
	await change(B)
	await dispatch('api::room.viewer.added', {room: '1', user: {id: 3}})
	await dispatch('api::room.viewer.added', {room: '2', user: {id: 4}})
	await dispatch('api::room.viewer.removed', {room: '1', user_id: 4})
	assert.deepEqual(state.roomViewers, [2, {id: 4}])
	await dispatch('api::room.viewer.removed', {room: '2', user_id: 4})
	assert.deepEqual(state.roomViewers, [2])
})

test('stream broadcasts, including empty slots, belong to the sending room', async () => {
	await change(B)
	for (const [name, key] of [['change', 'currentStream'], ['will_change', 'upcomingStream']]) {
		const send = (room, stream) => dispatch('api::room.stream.' + name, {room, stream})
		await send('2', {id: 2, url: 'live'})
		await send('1', {id: 1, url: 'old'})
		await send('1', null)
		assert.equal(state.rooms[1][key].id, 2)
		await send('2', null)
		assert.equal(state.rooms[1][key], null)
	}
})

test('a previous visit’s stream response cannot replace the live slot', async t => {
	await change(A)
	const pending = Promise.withResolvers()
	t.mock.method(globalThis, 'fetch', () => pending.promise)
	const first = dispatch('fetchCurrentStream', A.id)
	await change(B)
	await change(A)
	await dispatch('api::room.stream.change', {room: '1', stream: {id: 2, url: 'live'}})
	pending.resolve({ok: true, json: async () => ({id: 1, url: 'old'})})
	await first
	assert.equal(state.rooms[0].currentStream.id, 2)
	assert.equal(state.lastKnownStreamId, 2)
})

test('old lists arriving in socket order while the new room is entering stay hidden', async t => {
	const pending = delayCalls(t, ['poll.list', 'question.list'])
	const first = change(A)
	await Promise.resolve()
	const entry = Promise.withResolvers()
	t.mock.method(console, 'warn', () => {})
	api.call = name => name === 'room.enter' ? entry.promise : Promise.reject(new Error(name))
	const second = change(B)
	pending['poll.list'].resolve([{id: 1}])
	pending['question.list'].resolve([{id: 1}])
	await first
	assert.deepEqual(snapshot(), [null, null, null])
	entry.reject(new Error('timeout'))
	await second
	assert.deepEqual(snapshot(), [[], [], []])
})

test('a stopped stream poll cannot schedule retries in the next room', async t => {
	globalThis.document = new EventTarget()
	t.after(() => { delete globalThis.document })
	const pending = Promise.withResolvers()
	t.mock.method(globalThis, 'fetch', () => pending.promise)
	await change(A)
	await dispatch('startStreamPolling', A.id)
	await dispatch('stopStreamPolling')
	await change(B)
	pending.reject(new Error('timeout'))
	await new Promise(resolve => setImmediate(resolve))
	assert.equal(state.streamPollingErrorCount, 0)
	assert.equal(state.streamPollInterval, null)
})
