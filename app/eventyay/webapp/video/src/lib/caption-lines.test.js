import test from 'node:test'
import assert from 'node:assert/strict'
import { applyCaption, createCaptionLines, dropLiveLine, reconnectDelay } from './caption-lines.js'

const partial = (text, segment_id) => ({ status: 'partial', text, segment_id })
const final = (text, segment_id, seq) => ({ status: 'final', text, segment_id, seq })
const clear = { status: 'clear', text: '' }
const texts = state => state.lines.map(line => line.text)

function show(messages, maxLines) {
	return messages.reduce((state, message) => applyCaption(state, message, maxLines), createCaptionLines())
}

test('a sentence grows in place and survives a clear once committed', () => {
	const first = show([partial('Good', 'a')])
	const continued = applyCaption(first, partial('Good morning', 'a'))
	assert.deepEqual(texts(continued), ['Good morning'])
	const finished = applyCaption(continued, final('Good morning.', 'a', 1))
	assert.equal(finished.lines[0].id, first.lines[0].id)
	assert.deepEqual(texts(applyCaption(finished, clear)), ['Good morning.'])
})

test('both a clear and a lost connection discard only the unfinished sentence', () => {
	const state = show([final('One.', 'a', 1), partial('Tw', 'b')])
	assert.deepEqual(texts(applyCaption(state, clear)), ['One.'])
	assert.deepEqual(texts(dropLiveLine(state)), ['One.'])
})

test('replayed finals update in place and stale partials cannot reopen them', () => {
	const state = show([final('One.', 'a', 1), final('Two.', 'b', 2), final('One!', 'a', 1), partial('On', 'a')])
	assert.deepEqual(texts(state), ['One!', 'Two.'])
	assert.deepEqual(texts(dropLiveLine(state)), ['One!', 'Two.'])
})

test('a late final fills a gap without overwriting the live sentence', () => {
	const state = show([final('One.', 'a', 1), final('Three.', 'c', 3), partial('Fo', 'd'), final('Two.', 'b', 2)])
	assert.deepEqual(texts(state), ['One.', 'Two.', 'Three.', 'Fo'])
	assert.deepEqual(texts(applyCaption(state, final('Four.', 'd', 4))), ['One.', 'Two.', 'Three.', 'Four.'])
})

test('a new partial replaces an abandoned one within the rolling line limit', () => {
	const state = show([final('1', 'a', 1), final('2', 'b', 2), partial('3', 'c')], 2)
	assert.deepEqual(texts(state), ['2', '3'])
	assert.deepEqual(texts(applyCaption(state, partial('4', 'd'), 2)), ['2', '4'])
})

test('without segment IDs identical sentences are distinct and blank updates are ignored', () => {
	const state = show([partial('Hal'), final('Hallo.'), final('Hallo.'), final('  ')])
	assert.deepEqual(texts(state), ['Hallo.', 'Hallo.'])
})

test('reconnecting backs off with jitter and caps the delay at 15 seconds', () => {
	const delays = [0, 1, 2, 3, 4, 50].map(attempt => reconnectDelay(attempt, () => 0.5))
	assert.deepEqual(delays, [1000, 2000, 4000, 8000, 15000, 15000])
	assert.equal(reconnectDelay(0, () => 0), 750)
	assert.equal(reconnectDelay(0, () => 1), 1250)
	assert.equal(reconnectDelay(50, () => 1), 15000)
})
