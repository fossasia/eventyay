import test from 'node:test'
import assert from 'node:assert/strict'
import { InterpretationAudio } from './interpretation-audio.js'

// Fake clock: `advance` runs what is due, in order.
function createClock() {
	const pending = new Map()
	let now = 0
	let nextId = 1
	return {
		pending,
		set(callback, delay) {
			pending.set(nextId, { callback, at: now + delay })
			return nextId++
		},
		clear(id) {
			pending.delete(id)
		},
		async advance(ms) {
			const end = now + ms
			for (;;) {
				const [id, timer] = [...pending].sort((a, b) => a[1].at - b[1].at)[0] || []
				if (!timer || timer.at > end) break
				now = timer.at
				pending.delete(id)
				await timer.callback()
				await flush()
			}
			now = end
		}
	}
}

const flush = () => new Promise(resolve => setImmediate(resolve))

function setup({ hasStream = true, isSpeaking = true, knowsEnergy = true } = {}) {
	const world = { hasStream, isSpeaking, knowsEnergy, events: [], clients: [], connects: 0, clock: createClock() }
	let energy = 0
	world.audio = new InterpretationAudio('https://media.example/fr/whep', {}, {
		onPlaying: () => world.events.push('playing'),
		onWaiting: () => world.events.push('waiting'),
		timers: world.clock,
		createClient: (_url, _element, { onStateChange }) => {
			const client = {
				closed: false,
				setState: onStateChange,
				async connect() {
					world.connects++
					if (!world.hasStream) throw new Error('WHEP endpoint returned 404')
					onStateChange('connected')
				},
				async soundEnergy() {
					if (!world.knowsEnergy) return null
					if (world.isSpeaking) energy += 0.01
					return energy
				},
				disconnect() {
					this.closed = true
				}
			}
			world.clients.push(client)
			return client
		}
	})
	world.start = async() => {
		await world.audio.start()
		await flush()
	}
	return world
}

test('keeps asking for the stream until the interpreter goes on air', async() => {
	const world = setup({ hasStream: false })
	await world.start()
	await world.clock.advance(2000 + 3000 + 5000 + 8000 + 8000)
	assert.equal(world.connects, 6)
	assert.deepEqual(world.events, ['waiting'])

	world.hasStream = true
	await world.clock.advance(8000)
	assert.deepEqual(world.events, ['waiting', 'playing'])
	assert.equal(world.clients.filter(client => !client.closed).length, 1)
})

test('a silent stream is not an interpreter', async() => {
	const world = setup({ isSpeaking: false })
	await world.start()
	await world.clock.advance(60000)
	assert.deepEqual(world.events, ['waiting'])

	world.isSpeaking = true
	await world.clock.advance(500)
	assert.deepEqual(world.events, ['waiting', 'playing'])
	assert.equal(world.connects, 1)
})

test('a pause keeps the interpreter, a long silence brings the original back', async() => {
	const world = setup()
	await world.start()
	world.isSpeaking = false
	await world.clock.advance(9000)
	world.isSpeaking = true
	await world.clock.advance(1000)
	assert.deepEqual(world.events, ['waiting', 'playing'])

	world.isSpeaking = false
	await world.clock.advance(10000)
	assert.deepEqual(world.events, ['waiting', 'playing', 'waiting'])
	world.isSpeaking = true
	await world.clock.advance(500)
	assert.equal(world.events.at(-1), 'playing')
})

test('trusts the connection when the browser reports no sound energy', async() => {
	const world = setup({ knowsEnergy: false })
	await world.start()
	assert.deepEqual(world.events, ['waiting'])
	await world.clock.advance(3000)
	assert.deepEqual(world.events, ['waiting', 'playing'])
	await world.clock.advance(60000)
	assert.deepEqual(world.events, ['waiting', 'playing'])
	assert.equal(world.clock.pending.size, 1)
})

test('listens for silence once the sound energy becomes known', async() => {
	const world = setup({ knowsEnergy: false })
	await world.start()
	await world.clock.advance(3000)
	assert.deepEqual(world.events, ['waiting', 'playing'])

	world.knowsEnergy = true
	await world.clock.advance(500)
	world.isSpeaking = false
	await world.clock.advance(10000)
	assert.deepEqual(world.events, ['waiting', 'playing', 'waiting'])
	world.isSpeaking = true
	await world.clock.advance(500)
	assert.equal(world.events.at(-1), 'playing')
})

test('a failed connection brings the original back and recovers', async() => {
	const world = setup()
	await world.start()
	world.clients[0].setState('failed')
	assert.deepEqual(world.events, ['waiting', 'playing', 'waiting'])
	await world.clock.advance(2000)
	assert.equal(world.events.at(-1), 'playing')
})

test('a short network problem does not interrupt the interpreter', async() => {
	const world = setup()
	await world.start()
	world.clients[0].setState('disconnected')
	await world.clock.advance(3000)
	world.clients[0].setState('connected')
	await world.clock.advance(5000)
	assert.deepEqual(world.events, ['waiting', 'playing'])

	world.clients[0].setState('disconnected')
	await world.clock.advance(4000)
	assert.equal(world.events.at(-1), 'waiting')
})

test('nothing happens after it was stopped', async() => {
	const world = setup()
	await world.start()
	const [client] = world.clients
	world.audio.stop()
	client.setState('connected')
	await world.clock.advance(60000)
	assert.equal(world.clock.pending.size, 0)
	assert.equal(world.connects, 1)
	assert.deepEqual(world.events, ['waiting', 'playing'])
	assert.ok(client.closed)
})

test('a connection that fails after it was stopped is not retried', async() => {
	const world = setup({ hasStream: false })
	const started = world.audio.start()
	world.audio.stop()
	await started
	assert.equal(world.clock.pending.size, 0)
})
