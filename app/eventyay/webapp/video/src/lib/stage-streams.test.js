/**
 * Stage stream auto start.
 * Run: node --test src/lib/stage-streams.test.js
 */
import test from 'node:test'
import assert from 'node:assert/strict'
import { shouldAutoStartStream } from './stage-streams.js'

test('streams auto start by default', () => {
	assert.equal(shouldAutoStartStream(undefined, undefined), true)
	assert.equal(shouldAutoStartStream({}, null), true)
	assert.equal(shouldAutoStartStream({}, {config: {}}), true)
	assert.equal(shouldAutoStartStream({autoStart: true}, null), true)
})

test('stage autoStart=false is respected when no stream is scheduled', () => {
	assert.equal(shouldAutoStartStream({autoStart: false}, null), false)
})

test('the scheduled stream setting wins over the stage setting', () => {
	assert.equal(shouldAutoStartStream({autoStart: false}, {config: {}}), true)
	assert.equal(shouldAutoStartStream({autoStart: true}, {config: {autoStart: false}}), false)
	assert.equal(shouldAutoStartStream({}, {}), true)
})

test('an old disableAutoplay preference no longer affects auto start', () => {
	const previous = globalThis.localStorage
	globalThis.localStorage = {disableAutoplay: 'true'}
	try {
		assert.equal(shouldAutoStartStream({}, null), true)
		assert.equal(shouldAutoStartStream({}, {config: {}}), true)
	} finally {
		globalThis.localStorage = previous
	}
})
