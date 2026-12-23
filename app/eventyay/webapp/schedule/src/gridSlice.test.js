/**
 * Verifies unambiguous grid slice naming and non-overlapping row placement across DST fall-back.
 * Run: node --test src/gridSlice.test.js
 */
import test from 'node:test'
import assert from 'node:assert/strict'
import moment from 'moment-timezone'
import {
	buildGridTemplateRows,
	buildTimeslices,
	daysOccupiedBySession,
	getSessionGridRow,
	getSliceLabel,
	getSliceName,
	getVisibleTimeslices,
} from './gridSlice.js'
import {
	buildPrintBlockGridStyle,
	buildPrintChunks,
	chunkSessionStyle,
} from './schedulePrint.js'
import {
	computeShiftColumnLayout,
	computeShiftOverlapPlacement,
} from './teamshifts-adapter/index.js'

const TZ = 'America/New_York'

function parseRowNames (gridTemplateRows) {
	return [...gridTemplateRows.matchAll(/\[([^\]]+)\]/g)].map(match => match[1])
}

function assertDisjointSessionRows (gridTemplateRows, firstSession, secondSession) {
	const lineNames = parseRowNames(gridTemplateRows)
	assert.equal(new Set(lineNames).size, lineNames.length, 'every CSS grid line name must be unique')

	const [s1Start, s1End] = getSessionGridRow(firstSession).split(' / ')
	const [s2Start, s2End] = getSessionGridRow(secondSession).split(' / ')

	const idx1Start = lineNames.indexOf(s1Start)
	const idx1End = lineNames.indexOf(s1End)
	const idx2Start = lineNames.indexOf(s2Start)
	const idx2End = lineNames.indexOf(s2End)

	assert.ok(idx1Start >= 0 && idx1End > idx1Start, `first session lines must exist in order: ${s1Start} / ${s1End}`)
	assert.ok(idx2Start >= 0 && idx2End > idx2Start, `second session lines must exist in order: ${s2Start} / ${s2End}`)
	assert.ok(idx1End <= idx2Start, `sessions must not overlap: [${idx1Start}, ${idx1End}) vs [${idx2Start}, ${idx2End})`)
}

test('getSliceName distinguishes repeated local hours during America/New_York DST fall-back', () => {
	const firstOneAm = moment.tz('2026-11-01T05:00:00Z', TZ) // 01:00-04:00 (EDT)
	const secondOneAm = moment.tz('2026-11-01T06:00:00Z', TZ) // 01:00-05:00 (EST)

	assert.equal(firstOneAm.format('MM-DD-HH-mm'), '11-01-01-00')
	assert.equal(secondOneAm.format('MM-DD-HH-mm'), '11-01-01-00')

	const firstName = getSliceName(firstOneAm)
	const secondName = getSliceName(secondOneAm)

	assert.notEqual(firstName, secondName)
	assert.match(firstName, /^slice-[A-Za-z0-9_-]+$/)
	assert.match(secondName, /^slice-[A-Za-z0-9_-]+$/)
	assert.equal(firstName, getSliceName(moment.utc('2026-11-01T05:00:00Z')))
	assert.equal(secondName, getSliceName(moment.utc('2026-11-01T06:00:00Z')))
})

test('grid timeslices and rows keep 05:00Z and 06:00Z sessions separated on fall-back day', () => {
	const room = { id: 1, name: { en: 'Main Hall' } }
	const edtSession = {
		id: 'talk-edt',
		title: 'EDT 1:00 AM',
		room,
		start: moment.tz('2026-11-01T05:00:00Z', TZ),
		end: moment.tz('2026-11-01T05:30:00Z', TZ),
	}
	const estSession = {
		id: 'talk-est',
		title: 'EST 1:00 AM',
		room,
		start: moment.tz('2026-11-01T06:00:00Z', TZ),
		end: moment.tz('2026-11-01T06:30:00Z', TZ),
	}
	const sessions = [edtSession, estSession]
	const occupiedDays = new Set(sessions.flatMap(s => daysOccupiedBySession(s, TZ)))

	const slices = buildTimeslices({
		sessions,
		timeDensityMinutes: 30,
		occupiedDays,
		timezone: TZ,
	})

	const sliceInstants = slices.map(s => s.date.toISOString())
	assert.ok(sliceInstants.includes('2026-11-01T05:00:00.000Z'))
	assert.ok(sliceInstants.includes('2026-11-01T05:30:00.000Z'))
	assert.ok(sliceInstants.includes('2026-11-01T06:00:00.000Z'))
	assert.ok(sliceInstants.includes('2026-11-01T06:30:00.000Z'))

	const gridRows = buildGridTemplateRows(slices, { density: 'default', timeDensityMinutes: 30 })
	assertDisjointSessionRows(gridRows, edtSession, estSession)

	const visible = getVisibleTimeslices(slices, 30, TZ)
	const oneAmLabels = visible
		.filter(s => ['2026-11-01T05:00:00.000Z', '2026-11-01T06:00:00.000Z'].includes(s.date.toISOString()))
		.map(s => getSliceLabel(s, TZ))
	assert.deepEqual(oneAmLabels, ['1:00 AM', '1:00 AM'])
})

test('back-to-back 1-hour sessions across DST fall-back do not overlap', () => {
	const room = { id: 1, name: { en: 'Main Hall' } }
	const firstHour = {
		id: 'hour-1',
		title: 'First 1 AM Hour',
		room,
		start: moment.tz('2026-11-01T05:00:00Z', TZ),
		end: moment.tz('2026-11-01T06:00:00Z', TZ),
	}
	const secondHour = {
		id: 'hour-2',
		title: 'Second 1 AM Hour',
		room,
		start: moment.tz('2026-11-01T06:00:00Z', TZ),
		end: moment.tz('2026-11-01T07:00:00Z', TZ),
	}
	const sessions = [firstHour, secondHour]
	const occupiedDays = new Set(sessions.flatMap(s => daysOccupiedBySession(s, TZ)))

	const slices = buildTimeslices({
		sessions,
		timeDensityMinutes: 30,
		occupiedDays,
		timezone: TZ,
	})
	const gridRows = buildGridTemplateRows(slices, { density: 'default', timeDensityMinutes: 30 })
	assertDisjointSessionRows(gridRows, firstHour, secondHour)
})

test('print chunks and shift overlap placement distinguish repeated DST hours', () => {
	const room = { id: 1, name: { en: 'Main Hall' } }
	const first = {
		id: '1',
		title: 'First Shift',
		room,
		start: moment.tz('2026-11-01T05:00:00Z', TZ),
		end: moment.tz('2026-11-01T05:30:00Z', TZ),
	}
	const second = {
		id: '2',
		title: 'Second Shift',
		room,
		start: moment.tz('2026-11-01T06:00:00Z', TZ),
		end: moment.tz('2026-11-01T06:30:00Z', TZ),
	}
	const thirdSameRoomOverlap = {
		id: '3',
		title: 'Concurrent Second Shift',
		room,
		start: moment.tz('2026-11-01T06:00:00Z', TZ),
		end: moment.tz('2026-11-01T06:30:00Z', TZ),
	}
	const sessions = [first, second, thirdSameRoomOverlap]
	const occupiedDays = new Set(sessions.flatMap(s => daysOccupiedBySession(s, TZ)))
	const timeslices = buildTimeslices({
		sessions,
		timeDensityMinutes: 30,
		occupiedDays,
		timezone: TZ,
	})

	const chunks = buildPrintChunks({
		sessions,
		rooms: [room],
		timeslices,
		timezone: TZ,
		locale: 'en',
		timeDensityMinutes: 30,
		isProperSession: s => Boolean(s.id),
	})
	assert.equal(chunks.length, 1)
	assert.equal(chunks[0].blocks.length, 1)

	const printGridRows = chunks[0].blocks[0].gridStyle['grid-template-rows']
	assertDisjointSessionRows(printGridRows, first, second)
	assert.notEqual(
		chunkSessionStyle(first, [room])['grid-row'],
		chunkSessionStyle(second, [room])['grid-row'],
	)

	const directPrintStyle = buildPrintBlockGridStyle(timeslices, sessions, 1)['grid-template-rows']
	assertDisjointSessionRows(directPrintStyle, first, second)

	const columnLayout = computeShiftColumnLayout([room], sessions)
	const shift1Placement = computeShiftOverlapPlacement(first, sessions, columnLayout)
	const shift2Placement = computeShiftOverlapPlacement(second, sessions, columnLayout)
	assert.ok(shift1Placement && shift2Placement)
	assert.notEqual(shift1Placement.gridRow, shift2Placement.gridRow)
	assert.equal(shift1Placement.gridRow, `${getSliceName(first.start)} / ${getSliceName(first.end)}`)
	assert.equal(shift2Placement.gridRow, `${getSliceName(second.start)} / ${getSliceName(second.end)}`)
})
