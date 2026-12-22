import test from 'node:test'
import assert from 'node:assert/strict'
import { CaptionSocket } from './caption-socket.js'

// Fake clock: `advance` runs what is due, in order.
function createClock() {
	const pending = new Map()
	let now = 0
	let nextId = 1
	return {
		pending,
		set(callback, delay) {
			pending.set(nextId, { callback, at: now + delay, delay })
			return nextId++
		},
		clear(id) {
			pending.delete(id)
		},
		advance(ms) {
			const end = now + ms
			for (;;) {
				const [id, timer] = [...pending].sort((a, b) => a[1].at - b[1].at)[0] || []
				if (!timer || timer.at > end) break
				now = timer.at
				pending.delete(id)
				timer.callback()
			}
			now = end
		}
	}
}

function setup() {
	const world = { sockets: [], attempts: [], closes: 0, errors: 0, messages: [], clock: createClock(), network: new EventTarget() }
	world.captions = new CaptionSocket('wss://captions.example/ws/captions/fr', {
		onMessage: event => world.messages.push(event.data),
		onClose: () => world.closes++,
		onError: () => world.errors++,
		onAttemptsChange: attempts => world.attempts.push(attempts),
		timers: world.clock,
		random: () => 0.5,
		network: world.network,
		createSocket: url => {
			const socket = {
				url,
				closed: false,
				close() {
					this.closed = true
				},
				// The server or the network ends the connection.
				drop() {
					this.closed = true
					this.onclose?.()
				}
			}
			world.sockets.push(socket)
			return socket
		}
	})
	world.current = () => world.sockets.at(-1)
	world.goOnline = () => world.network.dispatchEvent(new Event('online'))
	return world
}

test('keeps reconnecting after many closes, waiting up to 15 seconds', () => {
	const world = setup()
	world.captions.start()
	const delays = []
	for (let i = 0; i < 8; i++) {
		world.current().drop()
		const [timer] = world.clock.pending.values()
		delays.push(timer.delay)
		world.clock.advance(timer.delay)
	}
	assert.equal(world.sockets.length, 9)
	assert.deepEqual(delays, [1000, 2000, 4000, 8000, 15000, 15000, 15000, 15000])
	assert.deepEqual(world.attempts, [1, 2, 3, 4, 5, 6, 7, 8])
	assert.equal(world.closes, 8)
})

test('a message resets the attempts, so the notice goes away', () => {
	const world = setup()
	world.captions.start()
	world.current().drop()
	world.clock.advance(1000)
	world.current().drop()
	world.clock.advance(2000)
	assert.equal(world.captions.attempts, 2)

	world.current().onmessage({ data: '{"type":"caption"}' })
	assert.deepEqual(world.attempts, [1, 2, 0])
	assert.deepEqual(world.messages, ['{"type":"caption"}'])
	world.current().drop()
	assert.equal(world.clock.pending.values().next().value.delay, 1000)
})

test('coming back online reconnects at once instead of waiting', () => {
	const world = setup()
	world.captions.start()
	world.current().drop()
	world.clock.advance(1000)
	world.current().drop()
	assert.equal(world.clock.pending.size, 1)

	world.goOnline()
	assert.equal(world.sockets.length, 3)
	assert.equal(world.clock.pending.size, 0)
	world.clock.advance(60000)
	assert.equal(world.sockets.length, 3)
})

test('coming back online leaves an open connection alone', () => {
	const world = setup()
	world.captions.start()
	world.goOnline()
	assert.equal(world.sockets.length, 1)
	assert.equal(world.current().closed, false)
})

test('an error closes the socket and the close reconnects', () => {
	const world = setup()
	world.captions.start()
	world.current().onerror()
	assert.equal(world.errors, 1)
	assert.ok(world.current().closed)
	world.current().drop()
	world.clock.advance(1000)
	assert.equal(world.sockets.length, 2)
})

test('stopping closes the connection and ends all reconnecting', () => {
	const world = setup()
	world.captions.start()
	const socket = world.current()
	world.captions.stop()
	assert.ok(socket.closed)
	assert.equal(socket.onclose, null)

	world.goOnline()
	world.clock.advance(60000)
	assert.equal(world.sockets.length, 1)
	assert.equal(world.closes, 0)
})

test('stopping while waiting to reconnect cancels the wait', () => {
	const world = setup()
	world.captions.start()
	world.current().drop()
	assert.equal(world.clock.pending.size, 1)
	world.captions.stop()
	assert.equal(world.clock.pending.size, 0)
	world.goOnline()
	world.clock.advance(60000)
	assert.equal(world.sockets.length, 1)
})
