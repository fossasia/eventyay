import test from 'node:test'
import assert from 'node:assert/strict'
import { applyCaption, createCaptionLines, dropLiveLine, reconnectDelay } from './caption-lines.js'

const partial = (text, segment_id) => ({ status: 'partial', text, segment_id })
const final = (text, segment_id, seq) => ({ status: 'final', text, segment_id, seq })
const clear = { status: 'clear', text: '' }

function show(messages, maxLines) {
	return messages.reduce((state, message) => applyCaption(state, message, maxLines), createCaptionLines())
}
const texts = state => state.lines.map(line => line.text)

test('a sentence grows in place and stays after the clear', () => {
	const state = show([partial('Good', 'a'), partial('Good morning', 'a'), final('Good morning.', 'a', 1), clear])
	assert.deepEqual(texts(state), ['Good morning.'])
	assert.equal(state.lines[0].id, 1)
})

test('an unfinished sentence goes with the clear', () => {
	assert.deepEqual(texts(show([final('One.', 'a', 1), partial('Tw', 'b'), clear])), ['One.'])
})

test('a repeated final shows once, with its latest text', () => {
	const state = show([final('One.', 'a', 1), final('Two.', 'b', 2), final('One!', 'a', 1)])
	assert.deepEqual(texts(state), ['One!', 'Two.'])
})

test('a late partial of a finished sentence is ignored', () => {
	const state = show([final('One.', 'a', 1), partial('On', 'a')])
	assert.deepEqual(texts(state), ['One.'])
	assert.equal(state.liveId, null)
})

test('a late final goes to its place', () => {
	const state = show([final('One.', 'a', 1), final('Three.', 'c', 3), partial('Fo', 'd'), final('Two.', 'b', 2)])
	assert.deepEqual(texts(state), ['One.', 'Two.', 'Three.', 'Fo'])
	assert.deepEqual(texts(applyCaption(state, final('Four.', 'd', 4))), ['One.', 'Two.', 'Three.', 'Four.'])
})

test('a new sentence replaces an unfinished one', () => {
	assert.deepEqual(texts(show([partial('On', 'a'), partial('Tw', 'b')])), ['Tw'])
})

test('messages without an ID still work', () => {
	const state = show([partial('Hal'), final('Hallo.'), final('Hallo.'), { status: 'final', text: '  ' }])
	assert.deepEqual(texts(state), ['Hallo.', 'Hallo.'])
})

test('only the last lines are kept', () => {
	const state = show([final('1', 'a', 1), final('2', 'b', 2), partial('3', 'c')], 2)
	assert.deepEqual(texts(state), ['2', '3'])
	assert.deepEqual(texts(show([partial('4', 'd')], 2)), ['4'])
})

test('a lost connection drops the unfinished sentence only', () => {
	assert.deepEqual(texts(dropLiveLine(show([final('One.', 'a', 1), partial('Tw', 'b')]))), ['One.'])
})

test('reconnecting slows down but never stops', () => {
	const delays = [0, 1, 2, 3, 4, 50].map(attempt => reconnectDelay(attempt, () => 0.5))
	assert.deepEqual(delays, [1000, 2000, 4000, 8000, 15000, 15000])
	assert.equal(reconnectDelay(0, () => 0), 750)
	assert.equal(reconnectDelay(0, () => 1), 1250)
})

test('reconnecting never waits longer than 15 seconds', () => {
	assert.equal(reconnectDelay(4, () => 0.9), 15000)
	assert.equal(reconnectDelay(50, () => 1), 15000)
	assert.equal(reconnectDelay(4, () => 0), 11250)
})
