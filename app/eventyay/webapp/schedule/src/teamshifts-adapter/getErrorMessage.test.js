/**
 * Checks that TeamShifts error reasons reach the shift dialogs.
 * Run: node --test src/teamshifts-adapter/getErrorMessage.test.js
 */
import test from 'node:test'
import assert from 'node:assert/strict'
import moment from 'moment-timezone'
import { computeShiftColumnLayout, computeShiftOverlapPlacement, getCanSelfSignup, getErrorMessage, getSliceName, hasShiftStarted } from './index.js'

function errorResponse (body, contentType, status = 400) {
	return new Response(body, { status, headers: { 'Content-Type': contentType } })
}

test('reads detail and error from JSON responses', async () => {
	assert.equal(await getErrorMessage(errorResponse('{"detail": "Role capacity has been reached."}', 'application/json')), 'Role capacity has been reached.')
	assert.equal(await getErrorMessage(errorResponse('{"error": "Invalid value"}', 'application/json')), 'Invalid value')
	assert.equal(await getErrorMessage(errorResponse('{"detail": ["Not a string"], "error": "Invalid value"}', 'application/json')), 'Invalid value')
})

test('reads plain-text error bodies', async () => {
	assert.equal(await getErrorMessage(errorResponse("'end' must be after 'start'.", 'text/html; charset=utf-8')), "'end' must be after 'start'.")
})

test('returns an empty string when there is no message to show', async () => {
	assert.equal(await getErrorMessage(errorResponse('', 'text/html')), '')
	assert.equal(await getErrorMessage(errorResponse('{"status": "error"}', 'application/json')), '')
	assert.equal(await getErrorMessage(errorResponse('{"detail": {"end": ["Invalid"]}, "error": " "}', 'application/json')), '')
	assert.equal(await getErrorMessage(errorResponse('<!doctype html><title>Not Found</title>', 'text/html')), '')
})

test('does not show server errors or long plain-text bodies', async () => {
	assert.equal(await getErrorMessage(errorResponse('Traceback (most recent call last):\n  File "views.py"', 'text/plain', 500)), '')
	assert.equal(await getErrorMessage(errorResponse('Bad Gateway', 'text/plain', 502)), '')
	assert.equal(await getErrorMessage(errorResponse('{"detail": "Internal error: relation does not exist"}', 'application/json', 500)), '')
	assert.equal(await getErrorMessage(errorResponse('x'.repeat(301), 'text/plain')), '')
	assert.equal(await getErrorMessage(errorResponse(JSON.stringify({ detail: 'x'.repeat(301) }), 'application/json')), '')
	assert.equal(await getErrorMessage(undefined), '')
})

test('getCanSelfSignup defaults to true and respects explicit false', () => {
	assert.equal(getCanSelfSignup(null), true)
	assert.equal(getCanSelfSignup(undefined), true)
	assert.equal(getCanSelfSignup({}), true)
	assert.equal(getCanSelfSignup({ schedule: {} }), true)
	assert.equal(getCanSelfSignup({ schedule: { can_self_signup: true } }), true)
	assert.equal(getCanSelfSignup({ can_self_signup: true }), true)

	assert.equal(getCanSelfSignup({ schedule: { can_self_signup: false } }), false)
	assert.equal(getCanSelfSignup({ can_self_signup: false }), false)
	assert.equal(getCanSelfSignup({ value: { schedule: { can_self_signup: false } } }), false)
	assert.equal(getCanSelfSignup({ value: { can_self_signup: false } }), false)
})

test('hasShiftStarted is true once the start time is reached', () => {
	const now = moment('2030-05-01T10:00:00Z')
	assert.equal(hasShiftStarted({ start: moment('2030-05-01T10:01:00Z') }, now), false)
	assert.equal(hasShiftStarted({ start: moment('2030-05-01T10:00:00Z') }, now), true)
	assert.equal(hasShiftStarted({ start: moment('2030-05-01T09:00:00Z') }, now), true)
	assert.equal(hasShiftStarted({ start: null }, now), false)
	assert.equal(hasShiftStarted({ start: moment('2030-05-01T09:00:00Z') }, null), false)
})

test('getCanSelfSignup turns false once the close time passes', () => {
	const closesAt = '2030-05-01T10:00:00+00:00'
	assert.equal(getCanSelfSignup({ can_self_signup: true, self_signup_closes_at: closesAt }, moment('2030-05-01T09:59:00Z')), true)
	assert.equal(getCanSelfSignup({ can_self_signup: true, self_signup_closes_at: closesAt }, moment('2030-05-01T10:00:00Z')), false)
	assert.equal(getCanSelfSignup({ schedule: { can_self_signup: true, self_signup_closes_at: closesAt } }, moment('2030-05-01T11:00:00Z')), false)
	assert.equal(getCanSelfSignup({ can_self_signup: true, self_signup_closes_at: null }, moment('2030-05-01T11:00:00Z')), true)
	assert.equal(getCanSelfSignup({ can_self_signup: true, self_signup_closes_at: closesAt }), true)
})

test('getSliceName keeps distinct instants in repeated DST hour unique', () => {
	const first = moment.tz('2026-11-01T05:00:00Z', 'America/New_York')
	const second = moment.tz('2026-11-01T06:00:00Z', 'America/New_York')
	assert.equal(first.format('HH:mm'), '01:00')
	assert.equal(second.format('HH:mm'), '01:00')
	assert.notEqual(getSliceName(first), getSliceName(second))
	assert.equal(getSliceName(first), getSliceName(moment.utc('2026-11-01T05:00:00Z')))

	const room = { id: 1, name: 'Main Hall' }
	const s1 = { id: 1, room, start: first, end: moment.tz('2026-11-01T06:30:00Z', 'America/New_York') }
	const s2 = { id: 2, room, start: second, end: moment.tz('2026-11-01T06:30:00Z', 'America/New_York') }
	const placement = computeShiftOverlapPlacement(s2, [s1, s2], computeShiftColumnLayout([room], [s1, s2]))
	assert.equal(placement.gridRow, `${getSliceName(s2.start)} / ${getSliceName(s2.end)}`)
})
