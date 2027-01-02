import assert from 'node:assert/strict'
import test from 'node:test'
import { setImmediate } from 'node:timers/promises'
import { CaptionSocket } from './caption-socket.js'

const room = 'wss://captions.example/ws/captions/event-2-de'
const grant = { token: 'room+token/= &', caption_ws_urls: [room] }

function listen(access = () => grant, url = room) {
	const sockets = []
	const retries = []
	let requests = 0
	let denials = 0
	const connection = new CaptionSocket(url, {
		createSocket(url) {
			const socket = { url, close() {} }
			sockets.push(socket)
			return socket
		},
		timers: { set: fn => retries.push(fn), clear: () => {} },
		getListenerAccess: () => { requests++; return access() },
		onAccessDenied: () => { denials++ }
	})
	connection.start()
	return { connection, sockets, retries, requests: () => requests, denials: () => denials }
}

test('public captions and network retries do not request listener credentials', () => {
	const listener = listen()
	listener.sockets[0].onclose({ code: 1006 })
	listener.retries.shift()()
	assert.deepEqual(listener.sockets.map(socket => socket.url), [room, room])
	assert.equal(listener.requests(), 0)
})

test('a protected room gets one authorized retry until a message confirms access', async () => {
	const listener = listen()
	listener.sockets[0].onclose({ code: 4001 })
	await setImmediate()
	assert.equal(listener.requests(), 1)
	const second = listener.sockets[1]
	assert.equal(new URL(second.url).searchParams.get('token'), grant.token)
	second.onmessage({ data: '{}' })
	second.onclose({ code: 4001 })
	await setImmediate()
	assert.equal(listener.requests(), 2)
	listener.sockets[2].onclose({ code: 4001 })
	await setImmediate()
	assert.equal(listener.requests(), 2)
	assert.equal(listener.denials(), 1)
	assert.equal(listener.retries.length, 0)
})

test('a quiet protected booth can refresh an expired token after a network interruption', async () => {
	const listener = listen()
	listener.sockets[0].onclose({ code: 4001 })
	await setImmediate()
	listener.sockets[1].onclose({ code: 1006 })
	listener.retries.shift()()
	listener.sockets[2].onclose({ code: 4001 })
	await setImmediate()
	assert.equal(listener.requests(), 2)
	assert.equal(listener.denials(), 0)
	assert.equal(listener.sockets.length, 4)
})

test('a caption token cannot be sent to a different host, room or unapproved stream', async () => {
	for (const url of [
		room.replace('captions.example', 'other.example'), room.replace('-2-', '-3-'), room + '?extra=1'
	]) {
		const listener = listen(() => grant, url)
		listener.sockets[0].onclose({ code: 4001 })
		await setImmediate()
		assert.equal(listener.sockets.length, 1)
		assert.equal(listener.denials(), 1)
	}
	const legacy = listen(() => ({ token: 'no destinations' }))
	legacy.sockets[0].onclose({ code: 4001 })
	await setImmediate()
	assert.equal(legacy.sockets.length, 1)
	assert.equal(legacy.denials(), 1)
})

test('a room change during authorization cannot reopen the old socket', async () => {
	let finish
	const pending = new Promise(resolve => { finish = resolve })
	const listener = listen(() => pending)
	listener.sockets[0].onclose({ code: 4001 })
	listener.connection.reconnectNow()
	listener.connection.stop()
	finish(grant)
	await setImmediate()
	assert.equal(listener.sockets.length, 1)
	assert.equal(listener.denials(), 0)
})

test('wrong-event refusals and failed token requests stop instead of retrying anonymous access', async () => {
	const forbidden = listen()
	forbidden.sockets[0].onclose({ code: 4003 })
	assert.equal(forbidden.requests(), 0)
	assert.equal(forbidden.denials(), 1)
	for (const access of [() => null, async () => { throw new Error('offline') }]) {
		const listener = listen(access)
		listener.sockets[0].onclose({ code: 4001 })
		await setImmediate()
		assert.equal(listener.denials(), 1)
		assert.equal(listener.retries.length, 0)
	}
})
