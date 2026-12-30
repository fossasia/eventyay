/**
 * Regression tests for dialog backdrop pointer tracking (issue #9125).
 * Run: node --test src/utils/dialogBackdrop.test.js
 */
import test from 'node:test'
import assert from 'node:assert/strict'
import { createDialogBackdropTracker } from './dialogBackdrop.js'

test('drag starting inside dialog and releasing on backdrop does not close', () => {
	const tracker = createDialogBackdropTracker()
	const dialog = { id: 'session-modal' }
	const innerText = { id: 'abstract-text' }

	tracker.onPointerDown({ target: innerText, button: 0 }, dialog)
	tracker.onPointerUp({ target: dialog, button: 0 }, dialog)
	assert.equal(tracker.shouldCloseOnClick({ target: dialog }, dialog), false)
})

test('reverse drag starting on backdrop and releasing inside dialog does not close', () => {
	const tracker = createDialogBackdropTracker()
	const dialog = { id: 'session-modal' }
	const innerText = { id: 'abstract-text' }

	tracker.onPointerDown({ target: dialog, button: 0 }, dialog)
	tracker.onPointerUp({ target: innerText, button: 0 }, dialog)
	assert.equal(tracker.shouldCloseOnClick({ target: dialog }, dialog), false)
})

test('direct click starting and ending on backdrop closes the dialog', () => {
	const tracker = createDialogBackdropTracker()
	const dialog = { id: 'session-modal' }

	tracker.onPointerDown({ target: dialog, button: 0 }, dialog)
	tracker.onPointerUp({ target: dialog, button: 0 }, dialog)
	assert.equal(tracker.shouldCloseOnClick({ target: dialog }, dialog), true)
	// State must reset after handling the click.
	assert.equal(tracker.shouldCloseOnClick({ target: dialog }, dialog), false)
})

test('normal interaction inside the dialog keeps it open', () => {
	const tracker = createDialogBackdropTracker()
	const dialog = { id: 'session-modal' }
	const innerText = { id: 'description-text' }

	tracker.onPointerDown({ target: innerText, button: 0 }, dialog)
	tracker.onPointerUp({ target: innerText, button: 0 }, dialog)
	assert.equal(tracker.shouldCloseOnClick({ target: innerText }, dialog), false)
})

test('pointercancel and reset clear stale backdrop state', () => {
	const tracker = createDialogBackdropTracker()
	const dialog = { id: 'session-modal' }

	tracker.onPointerDown({ target: dialog, button: 0 }, dialog)
	tracker.onPointerUp({ target: dialog, button: 0 }, dialog)
	tracker.onPointerCancel()
	assert.equal(tracker.shouldCloseOnClick({ target: dialog }, dialog), false)

	tracker.onPointerDown({ target: dialog, button: 0 }, dialog)
	tracker.onPointerUp({ target: dialog, button: 0 }, dialog)
	tracker.reset()
	assert.equal(tracker.shouldCloseOnClick({ target: dialog }, dialog), false)
})

test('non-primary pointer button on backdrop does not arm close', () => {
	const tracker = createDialogBackdropTracker()
	const dialog = { id: 'session-modal' }

	tracker.onPointerDown({ target: dialog, button: 2 }, dialog)
	tracker.onPointerUp({ target: dialog, button: 2 }, dialog)
	assert.equal(tracker.shouldCloseOnClick({ target: dialog }, dialog), false)
})
