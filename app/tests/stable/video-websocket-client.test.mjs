import assert from 'node:assert/strict'
import {test} from 'node:test'
import WebSocketClient from '../../eventyay/webapp/video/src/lib/WebSocketClient.js'

function setup(t, random = 0) {
	const sockets = []
	class FakeSocket extends EventTarget {
		static OPEN = 1
		static CLOSING = 2

		readyState = 0
		sent = []

		constructor() {
			super()
			sockets.push(this)
		}

		open() {
			this.readyState = FakeSocket.OPEN
			this.dispatchEvent(new Event('open'))
		}

		send(payload) {
			this.sent.push(JSON.parse(payload))
		}

		close() {
			this.readyState = FakeSocket.CLOSING
		}

		finishClose(code = 1006) {
			this.readyState = 3
			this.dispatchEvent(Object.assign(new Event('close'), {code}))
		}

		message(payload) {
			this.dispatchEvent(new MessageEvent('message', {data: JSON.stringify(payload)}))
		}
	}

	const originals = {WebSocket: globalThis.WebSocket, window: globalThis.window, location: globalThis.location}
	globalThis.WebSocket = FakeSocket
	globalThis.window = {}
	t.after(() => {
		for (const [key, value] of Object.entries(originals)) {
			if (value === undefined) delete globalThis[key]
			else globalThis[key] = value
		}
	})
	t.mock.timers.enable({apis: ['setTimeout', 'Date'], now: 100000})
	t.mock.method(Math, 'random', () => random)
	t.mock.method(console, 'info', () => {})
	t.mock.method(console, 'warn', () => {})
	const client = new WebSocketClient('wss://event.example', {joinTimeout: 2000, pingInterval: 1000})
	client.connect()
	return {client, sockets, tick: (milliseconds) => t.mock.timers.tick(milliseconds)}
}

test('automatic retries double to the cap and keep sampling within the window', async (t) => {
	for (const [random, delays] of [[0, [500, 1000, 2000, 4000, 8000, 8000]], [1 - Number.EPSILON, [999, 1999, 3999, 7999, 15999, 15999]]]) {
		await t.test('random sample ' + random, (t) => {
			const {sockets, tick} = setup(t, random)
			for (const [i, delay] of delays.entries()) {
				sockets[i].finishClose(i ? 1006 : 1000)
				tick(delay - 1)
				assert.equal(sockets.length, i + 1)
				tick(1)
				assert.equal(sockets.length, i + 2)
			}
		})
	}
})

test('only successful authentication resets the retry delay', (t) => {
	const {sockets, tick} = setup(t)
	sockets[0].finishClose()
	tick(500)
	sockets[1].open()
	sockets[1].message(['pong', 100500])
	sockets[1].finishClose()
	tick(999)
	assert.equal(sockets.length, 2)
	tick(1)
	sockets[2].open()
	sockets[2].message(['authenticated', {}])
	sockets[2].finishClose()
	tick(499)
	assert.equal(sockets.length, 3)
	tick(1)
	assert.equal(sockets.length, 4)
})

test('explicit retry replaces both a connecting and an unauthenticated open socket', (t) => {
	const {client, sockets, tick} = setup(t)
	let reconnecting = 0
	client.on('reconnecting', () => reconnecting++)
	client.reconnect()
	assert.equal(sockets.length, 2)
	assert.equal(sockets[0].readyState, 2)
	sockets[1].open()
	client.reconnect()
	assert.equal(sockets.length, 3)
	assert.equal(sockets[1].readyState, 2)
	sockets[0].finishClose()
	sockets[1].message(['authenticated', {}])
	sockets[1].finishClose()
	tick(2000)
	assert.equal(sockets.length, 3)
	assert.equal(reconnecting, 2)
})

test('connect respects automatic backoff and explicit retry preserves failure count', (t) => {
	const {client, sockets, tick} = setup(t)
	sockets[0].finishClose()
	client.connect()
	assert.equal(sockets.length, 1)
	client.reconnect()
	assert.equal(sockets.length, 2)
	tick(500)
	assert.equal(sockets.length, 2)
	sockets[1].finishClose()
	tick(999)
	assert.equal(sockets.length, 2)
	tick(1)
	assert.equal(sockets.length, 3)
})

test('retiring an authenticated socket blocks its late events and clears its timers and requests', async (t) => {
	const {client, sockets, tick} = setup(t)
	let closed = 0
	let joined = 0
	client.on('closed', () => closed++)
	client.on('joined', () => joined++)
	sockets[0].open()
	sockets[0].message(['authenticated', {}])
	const request = assert.rejects(client.call('room.test', {}), /reconnecting/)
	client.reconnect()
	assert.equal(sockets[0].readyState, 2)
	sockets[0].finishClose()
	sockets[0].message(['authenticated', {}])
	tick(10000)
	assert.equal(closed, 0)
	assert.equal(joined, 1)
	assert.equal(sockets.length, 2)
	await request
})

test('authentication and heartbeat timeouts disconnect before the native close event', (t) => {
	const {client, sockets, tick} = setup(t)
	let closed = 0
	client.on('closed', () => {
		assert.equal(client.socketState, 'closed')
		closed++
	})
	sockets[0].open()
	tick(2000)
	assert.equal(sockets[0].readyState, 2)
	assert.equal(closed, 1)
	tick(499)
	assert.equal(sockets.length, 1)
	tick(1)
	assert.equal(sockets.length, 2)
	sockets[0].finishClose()
	assert.equal(closed, 1)
	sockets[1].open()
	sockets[1].message(['authenticated', {}])
	tick(1000)
	assert.equal(sockets[1].sent.at(-1)[0], 'ping')
	tick(1000)
	assert.equal(sockets[1].readyState, 2)
	assert.equal(closed, 2)
	tick(500)
	assert.equal(sockets.length, 3)
	sockets[1].finishClose()
	assert.equal(closed, 2)
})

test('a closed socket cannot run its old join timeout while backoff is pending', (t) => {
	const {client, sockets, tick} = setup(t)
	let closed = 0
	client.on('closed', () => closed++)
	sockets[0].open()
	tick(1900)
	sockets[0].finishClose()
	tick(100)
	assert.equal(closed, 1)
	assert.equal(sockets.length, 1)
	tick(400)
	assert.equal(sockets.length, 2)
})

test('intentional close cancels scheduled recovery, even from a close listener', (t) => {
	const {client, sockets, tick} = setup(t)
	client.on('closed', () => client.close())
	sockets[0].finishClose()
	tick(16000)
	assert.equal(sockets.length, 1)
})

test('silent retirement and server reload leave no recovery timers', (t) => {
	const {client, sockets, tick} = setup(t)
	let closed = 0
	let reloads = 0
	client.on('closed', () => closed++)
	globalThis.location = {reload: () => reloads++}
	client.close({silent: true})
	sockets[0].finishClose()
	tick(16000)
	assert.equal(closed, 0)
	client.connect()
	sockets[1].open()
	sockets[1].message(['connection.reload', {}])
	sockets[1].finishClose()
	tick(16000)
	assert.equal(reloads, 1)
	assert.equal(closed, 1)
	assert.equal(sockets.length, 2)
})

test('replacement reaches fatal handling with and without a request ID', async (t) => {
	const {client, sockets, tick} = setup(t)
	const errors = []
	client.on('error', error => {
		errors.push(error.code)
		client.close()
	})
	sockets[0].open()
	const rpc = assert.rejects(client.call('room.test', {}), {name: 'APIError'})
	sockets[0].message(['error', 1, {code: 'room.invalid'}])
	await rpc
	assert.deepEqual(errors, [])
	const replaced = assert.rejects(client.call('room.test', {}), {name: 'APIError'})
	sockets[0].message(['error', 2, {code: 'connection.replaced'}])
	await replaced
	sockets[0].finishClose()
	tick(16000)
	assert.equal(sockets.length, 1)
	client.connect()
	sockets[1].open()
	sockets[1].message(['error', {code: 'connection.replaced'}])
	sockets[1].finishClose()
	tick(16000)
	assert.deepEqual(errors, ['connection.replaced', 'connection.replaced'])
	assert.equal(sockets.length, 2)
})

test('fatal authentication stops retries', (t) => {
	const {client, sockets, tick} = setup(t)
	client.on('error', error => {
		assert.equal(error.code, 'auth.invalid_token')
		client.close()
	})
	sockets[0].open()
	sockets[0].message(['error', {code: 'auth.invalid_token'}])
	sockets[0].finishClose()
	tick(16000)
	assert.equal(sockets.length, 1)
})
