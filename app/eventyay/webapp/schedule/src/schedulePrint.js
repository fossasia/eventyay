import moment from 'moment-timezone'
import { daysOccupiedBySession } from './utils'

export function getSliceName (date) {
	return `slice-${date.format('MM-DD-HH-mm')}`
}

// Empty gaps may start a new print row. A break that still holds a session stays with its start row.
export function splitSlicesOnEmptyGaps (slices) {
	const blocks = []
	let bucket = []
	for (const slice of slices || []) {
		bucket.push(slice)
		if (slice.gap && !slice.hasBreak) {
			blocks.push(bucket)
			bucket = []
		}
	}
	if (bucket.length) blocks.push(bucket)
	return blocks
}

// Keep an overnight session inside the calendar day being printed.
export function clipToPrintDay (startMs, endMs, dayStartMs, nextMidnightMs) {
	return [Math.max(startMs, dayStartMs), Math.min(endMs, nextMidnightMs)]
}

export function scheduleHoldsPrintCoverage (schedule, views) {
	return Boolean(schedule?.compact && !views.isTalkView && !views.isSpeakerView && !views.isFeaturedPage)
}

export function isPrintCoverageComplete ({ holds, schedule, currentTimezone, loadedDays, textReadyDays, needsText }) {
	if (!holds) return true
	if (schedule.view_timezone !== currentTimezone) return false
	const days = schedule.days || []
	if (!days.length) return true
	return days.every(day => loadedDays[day] && (!needsText || textReadyDays[day]))
}

export function sessionsForPrintGrid ({ holds, showGrid, sessionsMode, complete, sessions }) {
	if (!holds || !showGrid || sessionsMode || !complete) return null
	return sessions || []
}

export function browserIsFullscreen () {
	return Boolean(document.fullscreenElement || document.webkitFullscreenElement)
}

export function applyPrintFullscreenClass (active) {
	if (typeof document !== 'undefined' && document.documentElement) {
		document.documentElement.classList.toggle('schedule-print-fullscreen', Boolean(active))
	}
}

export function applyPrintCoverageClass (root, { forceClear = false, holdIncompletePrint = false, printReady = true, fallback = null } = {}) {
	const target = root?.classList ? root : fallback
	if (!target?.classList) return
	const incomplete = !forceClear && Boolean(holdIncompletePrint && !printReady)
	target.classList.toggle('schedule-print-incomplete', incomplete)
}

export function syncBeforePrint ({ isFullscreen, setPrintFullscreen, markCoverage }) {
	if (isFullscreen || browserIsFullscreen()) setPrintFullscreen(true)
	markCoverage()
}

export function syncAfterPrint ({ setPrintFullscreen, markCoverage }) {
	setPrintFullscreen(false)
	markCoverage(true)
}

export async function runSchedulePrint ({ isFullscreen, setPrintFullscreen, preparePrint, markCoverage, emitState, emitError }) {
	if (isFullscreen || browserIsFullscreen()) setPrintFullscreen(true)
	if (preparePrint) {
		try {
			await preparePrint()
		} catch (error) {
			console.error('Failed to prepare schedule for printing:', error)
			setPrintFullscreen(false)
			markCoverage(true)
			emitState(false)
			emitError(error)
			return
		}
	} else {
		emitState(true)
	}
	markCoverage()
	window.print()
}

function roomInList (room, rooms) {
	if (!room) return false
	return rooms.some(candidate => candidate === room || (candidate?.id != null && candidate.id === room.id))
}

export function chunkSessionStyle (session, chunkRooms) {
	let roomIndex = chunkRooms.indexOf(session.room)
	if (roomIndex < 0 && session.room?.id != null) {
		roomIndex = chunkRooms.findIndex(room => room?.id === session.room.id)
	}
	const gridRow = `${getSliceName(session.start)} / ${getSliceName(session.end)}`
	if (roomIndex > -1) {
		return { 'grid-row': gridRow, 'grid-column': roomIndex + 2 }
	}
	return { 'grid-row': gridRow, 'grid-column': `2 / ${chunkRooms.length + 2}` }
}

export function buildPrintBlockGridStyle (blockSlices, blockSessions, totalRooms) {
	const sliceNames = new Set(blockSlices.map(slice => slice.name))
	const rowsList = blockSlices.map((slice, index) => {
		const next = blockSlices[index + 1]
		let height = 36
		if (slice.isBlockEnd || (index === blockSlices.length - 1 && !slice.hasSession && !slice.hasBreak && slice.hasEnd)) {
			height = 0
		} else if (slice.gap) {
			height = 32
		} else if (slice.datebreak) {
			height = 28
		} else if (next) {
			height = Math.min(36, Math.max(12, next.date.diff(slice.date, 'minutes')))
		}
		return `[${slice.name}] minmax(${height}px, auto)`
	})
	const extraStartLines = []
	const extraEndSlices = new Set()
	for (const session of blockSessions || []) {
		if (session.start) {
			const startName = getSliceName(session.start)
			if (!sliceNames.has(startName)) {
				sliceNames.add(startName)
				extraStartLines.push(`[${startName}] 0px`)
			}
		}
		if (!session.end) continue
		const endName = getSliceName(session.end)
		if (!sliceNames.has(endName) && !extraEndSlices.has(endName)) {
			extraEndSlices.add(endName)
			rowsList.push(`[${endName}] 0px`)
		}
	}
	if (extraStartLines.length) rowsList.unshift(...extraStartLines)
	return {
		'--total-rooms': totalRooms,
		'grid-template-rows': rowsList.join(' ')
	}
}

export function buildPrintChunks ({ sessions, rooms, timeslices, timezone, locale, timeDensityMinutes, limitDays, isProperSession }) {
	const sessionList = sessions || []
	const roomList = rooms || []
	const sliceList = timeslices || []
	const chunkSize = 4
	const roomChunks = []
	for (let i = 0; i < roomList.length; i += chunkSize) {
		roomChunks.push(roomList.slice(i, i + chunkSize))
	}
	const effectiveRoomChunks = roomChunks.length ? roomChunks : [roomList]
	const minimumSliceMins = timeDensityMinutes || 30
	const allowedDays = limitDays?.length ? new Set(limitDays) : null
	const seenDays = new Set()
	const dayKeys = []
	for (const session of sessionList) {
		for (const day of daysOccupiedBySession(session, timezone)) {
			if (seenDays.has(day) || (allowedDays && !allowedDays.has(day))) continue
			seenDays.add(day)
			dayKeys.push(day)
		}
	}
	dayKeys.sort()
	if (!dayKeys.length) dayKeys.push(null)
	const chunks = []

	for (const dayKey of dayKeys) {
		const daySessions = dayKey
			? sessionList.filter(session => session.start && daysOccupiedBySession(session, timezone).includes(dayKey))
			: sessionList
		if (dayKey && !daySessions.length) continue
		const dayMoment = dayKey ? (timezone ? moment.tz(dayKey, timezone) : moment(dayKey)) : null
		const dayStartMs = dayMoment ? dayMoment.clone().startOf('day').valueOf() : -Infinity
		const nextMidnightMs = dayMoment ? dayMoment.clone().startOf('day').add(1, 'day').valueOf() : Infinity

		const rawDaySlices = dayKey
			? sliceList.filter(slice => {
				const d = timezone ? slice.date.clone().tz(timezone) : slice.date.clone()
				return d.format('YYYY-MM-DD') === dayKey
			})
			: sliceList
		const activeDaySlices = rawDaySlices
			.filter(slice => !slice.datebreak || slice.hasSession || slice.hasStart)
			.map((slice, idx, arr) => ({
				...slice,
				gap: (slice.dayEnd || idx === arr.length - 1) ? false : slice.gap
			}))
		const dayLabel = dayMoment
			? dayMoment.clone().locale(locale || 'en').format('dddd, D MMMM')
			: ''

		for (let rIdx = 0; rIdx < effectiveRoomChunks.length; rIdx++) {
			const chunkRooms = effectiveRoomChunks[rIdx]
			const chunkSessions = daySessions.filter(session => {
				if (!isProperSession(session)) {
					return !session.room || roomInList(session.room, chunkRooms)
				}
				return roomInList(session.room, chunkRooms)
			})
			if (!chunkSessions.length) continue
			let minStartMs = Infinity
			let maxEndMs = -Infinity
			for (const session of chunkSessions) {
				if (!session.start || !session.end) continue
				const [start, end] = clipToPrintDay(session.start.valueOf(), session.end.valueOf(), dayStartMs, nextMidnightMs)
				minStartMs = Math.min(minStartMs, start)
				maxEndMs = Math.max(maxEndMs, end)
			}
			const chunkSlices = activeDaySlices
				.filter(slice => {
					const t = slice.date.valueOf()
					return t >= minStartMs && t <= maxEndMs
				})
				.map((slice, idx, arr) => ({
					...slice,
					gap: idx === arr.length - 1 ? false : slice.gap
				}))
			const effectiveSlices = chunkSlices.length ? chunkSlices : activeDaySlices
			const blocks = []
			splitSlicesOnEmptyGaps(effectiveSlices).forEach((slices, index, groups) => {
				const isLast = index === groups.length - 1
				const startMs = slices[0].date.valueOf()
				const endMs = slices[slices.length - 1].date.valueOf()
				const blockSessions = chunkSessions.filter(session => {
					if (!session.start) return false
					const start = session.start.valueOf()
					const end = session.end ? session.end.valueOf() : start
					if (isLast) return end > startMs && start <= endMs
					return start < endMs && end > startMs
				})
				if (!blockSessions.length) return
				blocks.push({
					key: `${dayKey || 'all'}-${rIdx}-${blocks.length}`,
					visibleTimeslices: slices.filter((slice, idx, arr) =>
						!(idx === arr.length - 1 && !slice.hasSession && !slice.hasBreak && slice.hasEnd) &&
						slice.date.minute() % minimumSliceMins === 0
					),
					sessions: blockSessions,
					gridStyle: buildPrintBlockGridStyle(slices, blockSessions, chunkRooms.length)
				})
			})
			if (!blocks.length) continue
			chunks.push({
				key: `${dayKey || 'all'}-${rIdx}`,
				dayKey,
				dayLabel,
				rooms: chunkRooms,
				blocks,
			})
		}
	}
	return chunks
}
