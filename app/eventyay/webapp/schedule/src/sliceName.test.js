/**
 * Checks for DST-safe grid slice line names.
 * Run: node --test src/sliceName.test.js
 */
import test from 'node:test'
import assert from 'node:assert/strict'
import moment from 'moment-timezone'
import { getSliceName } from './sliceName.js'
import { computeShiftColumnLayout, computeShiftOverlapPlacement } from './teamshifts-adapter/index.js'

test('getSliceName keeps distinct instants in repeated DST hour unique', () => {
	const first = moment.tz('2026-11-01T05:00:00Z', 'America/New_York')
	const second = moment.tz('2026-11-01T06:00:00Z', 'America/New_York')

	assert.equal(first.format('HH:mm'), '01:00')
	assert.equal(second.format('HH:mm'), '01:00')
	assert.notEqual(getSliceName(first), getSliceName(second))
})

test('getSliceName is consistent across timezones for the same instant', () => {
	const utc = moment.utc('2026-11-01T05:00:00Z')
	const ny = moment.tz('2026-11-01T05:00:00Z', 'America/New_York')
	const london = moment.tz('2026-11-01T05:00:00Z', 'Europe/London')

	assert.equal(getSliceName(utc), getSliceName(ny))
	assert.equal(getSliceName(utc), getSliceName(london))
})

test('computeShiftOverlapPlacement uses the shared DST-safe slice line names', () => {
	const room = { id: 1, name: 'Main Hall' }
	const s1 = {
		id: 1,
		room,
		start: moment.tz('2026-11-01T05:00:00Z', 'America/New_York'),
		end: moment.tz('2026-11-01T06:30:00Z', 'America/New_York'),
	}
	const s2 = {
		id: 2,
		room,
		start: moment.tz('2026-11-01T06:00:00Z', 'America/New_York'),
		end: moment.tz('2026-11-01T06:30:00Z', 'America/New_York'),
	}
	const layout = computeShiftColumnLayout([room], [s1, s2])
	const placement = computeShiftOverlapPlacement(s2, [s1, s2], layout)

	assert.equal(placement.gridRow, `${getSliceName(s2.start)} / ${getSliceName(s2.end)}`)
})
