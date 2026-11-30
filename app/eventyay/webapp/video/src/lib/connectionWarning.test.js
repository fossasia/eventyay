/**
 * Delayed "Connection lost" warning.
 * Run: node --test src/lib/connectionWarning.test.js
 */
import test from 'node:test'
import assert from 'node:assert/strict'
import { CONNECTION_WARNING_DELAY, createConnectionWarning } from './connectionWarning.js'

function setup(t) {
	t.mock.timers.enable({apis: ['setTimeout']})
	const calls = []
	const warning = createConnectionWarning(show => calls.push(show))
	return { calls, warning }
}

test('stays quiet while the first connection is being made', (t) => {
	const { calls, warning } = setup(t)
	warning.update(false)
	t.mock.timers.tick(CONNECTION_WARNING_DELAY - 1)
	warning.update(true)
	t.mock.timers.tick(CONNECTION_WARNING_DELAY)
	assert.deepEqual(calls, [false])
})

test('a short drop is handled silently', (t) => {
	const { calls, warning } = setup(t)
	warning.update(true)
	warning.update(false)
	t.mock.timers.tick(2000)
	warning.update(true)
	t.mock.timers.tick(CONNECTION_WARNING_DELAY)
	assert.deepEqual(calls, [false, false])
})

test('shows the warning when the connection stays down', (t) => {
	const { calls, warning } = setup(t)
	warning.update(false)
	t.mock.timers.tick(CONNECTION_WARNING_DELAY)
	assert.deepEqual(calls, [true])
})

test('hides the warning once the connection is back', (t) => {
	const { calls, warning } = setup(t)
	warning.update(false)
	t.mock.timers.tick(CONNECTION_WARNING_DELAY)
	warning.update(true)
	assert.deepEqual(calls, [true, false])
})

test('cancel stops a pending warning', (t) => {
	const { calls, warning } = setup(t)
	warning.update(false)
	warning.cancel()
	t.mock.timers.tick(CONNECTION_WARNING_DELAY)
	assert.deepEqual(calls, [])
})
