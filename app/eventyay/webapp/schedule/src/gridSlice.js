import moment from 'moment-timezone'

const CSS_CUSTOM_IDENT_RE = /^slice-[A-Za-z0-9_-]+$/

export function getSliceName (date) {
	if (!date) return ''
	const ms = typeof date.valueOf === 'function' ? date.valueOf() : Number(date)
	if (!Number.isFinite(ms)) return ''
	const epochMinutes = Math.floor(ms / 60000)
	const utcKey = moment.utc(epochMinutes * 60000).format('YYYY-MM-DD-HH-mm')
	const name = `slice-${utcKey}`
	return CSS_CUSTOM_IDENT_RE.test(name) ? name : `slice-m${Math.abs(epochMinutes)}`
}

export function getSessionGridRow (session) {
	if (!session?.start || !session?.end) return ''
	return `${getSliceName(session.start)} / ${getSliceName(session.end)}`
}

/**
 * Calendar days a session or break actually occupies.
 * An end that falls exactly on local midnight does not occupy that next day.
 */
export function daysOccupiedBySession (session, timezone) {
	if (!session?.start) return []
	const start = timezone ? session.start.clone().tz(timezone) : session.start.clone()
	const end = (session.end || session.start).clone()
	const zonedEnd = timezone ? end.tz(timezone) : end
	let last = zonedEnd
	const midnight = zonedEnd.clone().startOf('day')
	if (zonedEnd.isAfter(start) && zonedEnd.isSame(midnight)) {
		last = zonedEnd.clone().subtract(1, 'millisecond')
	}
	const days = []
	for (let day = start.clone().startOf('day'); day.isSameOrBefore(last); day.add(1, 'day')) {
		days.push(day.format('YYYY-MM-DD'))
		if (days.length > 14) break
	}
	return days
}

export function sliceDayKey (date, timezone) {
	const zoned = timezone ? date.clone().tz(timezone) : date.clone()
	return zoned.format('YYYY-MM-DD')
}

export function keepScheduleSlice (slice, occupiedDays, timezone) {
	if (!slice || !occupiedDays?.size) return true
	if (occupiedDays.has(sliceDayKey(slice.date, timezone))) return true
	return Boolean(slice.hasEnd)
}

export function scheduleDayShowsCurrentTime (now, occupiedDays, timezone) {
	if (!now || !occupiedDays?.size) return true
	return occupiedDays.has(sliceDayKey(now, timezone))
}

export function buildTimeslices ({
	sessions = [],
	timeDensityMinutes = 30,
	occupiedDays = null,
	timezone = null,
	isProperSession = session => Boolean(session?.id),
} = {}) {
	const minimumSliceMins = timeDensityMinutes || 30
	const slices = []
	const slicesLookup = Object.create(null)
	const pushSlice = function (date, { hasSession = false, hasBreak = false, hasStart = false, hasEnd = false } = {}) {
		if (!date) return
		const name = getSliceName(date)
		let slice = slicesLookup[name]
		if (slice) {
			slice.hasSession = slice.hasSession || hasSession
			slice.hasBreak = slice.hasBreak || hasBreak
			slice.hasStart = slice.hasStart || hasStart
			slice.hasEnd = slice.hasEnd || hasEnd
		} else {
			const dayAnchor = timezone ? date.clone().tz(timezone) : date.clone()
			slice = {
				date,
				name,
				hasSession,
				hasBreak,
				hasStart,
				hasEnd,
				datebreak: date.valueOf() === dayAnchor.startOf('day').valueOf()
			}
			slices.push(slice)
			slicesLookup[name] = slice
		}
	}
	const fillHalfHours = function (start, end, { hasSession, hasBreak } = {}) {
		// fill to the nearest half hour, then each half hour, then fill to end
		let mins = end.diff(start, 'minutes')
		const zonedStart = timezone ? start.clone().tz(timezone) : start
		const zonedEnd = timezone ? end.clone().tz(timezone) : end
		const startingMins = minimumSliceMins - zonedStart.minute() % minimumSliceMins
		// buffer slices because we need to remove hasSession from the last one
		const halfHourSlices = []
		if (startingMins) {
			halfHourSlices.push(start.clone().add(startingMins, 'minutes'))
			mins -= startingMins
		}
		const endingMins = zonedEnd.minute() % minimumSliceMins
		for (let i = 1; i <= mins / minimumSliceMins; i++) {
			halfHourSlices.push(start.clone().add(startingMins + minimumSliceMins * i, 'minutes'))
		}

		if (endingMins) {
			halfHourSlices.push(end.clone().subtract(endingMins, 'minutes'))
		}

		// last slice is actually just after the end of the session and has no session
		const lastSlice = halfHourSlices.pop()
		halfHourSlices.forEach(slice => pushSlice(slice, { hasSession, hasBreak }))
		pushSlice(lastSlice)
	}
	for (const session of sessions) {
		if (!session?.start || !session?.end) continue
		const lastSlice = slices[slices.length - 1]
		// gap to last slice
		if (!lastSlice) {
			const dayStart = (timezone ? session.start.clone().tz(timezone) : session.start.clone()).startOf('day')
			pushSlice(dayStart)
		} else if (session.start.isAfter(lastSlice.date)) {
			fillHalfHours(lastSlice.date, session.start)
		}

		const isProper = isProperSession(session)
		// add start and end slices for the session itself
		pushSlice(session.start, { hasSession: isProper, hasBreak: !isProper, hasStart: true })
		pushSlice(session.end, { hasEnd: true })
		// add half hour slices between a session
		fillHalfHours(session.start, session.end, { hasSession: isProper, hasBreak: !isProper })
	}

	const sliceIsFraction = function (slice) {
		if (!slice) return
		const zoned = timezone ? slice.date.clone().tz(timezone) : slice.date
		return zoned.minute() % minimumSliceMins !== 0
	}

	const sliceShouldDisplay = function (slice, index) {
		if (!slice) return
		// keep slices with sessions or when changing dates, or when sessions start or immediately after they end
		if (slice.hasSession || slice.datebreak || slice.hasStart || slice.hasEnd) return true
		const prevSlice = slices[index - 1]
		const nextSlice = slices[index + 1]

		// keep non-whole slices
		if (sliceIsFraction(slice)) return true
		// keep slices before and after non-whole slices, if by session or break
		if (
			((prevSlice?.hasSession || prevSlice?.hasBreak || prevSlice?.hasEnd) && sliceIsFraction(prevSlice)) ||
			((nextSlice?.hasSession || nextSlice?.hasBreak) && sliceIsFraction(nextSlice)) ||
			((!nextSlice?.hasSession || !nextSlice?.hasBreak) && (slice.hasSession || slice.hasBreak) && sliceIsFraction(nextSlice))
		) return true
		// but drop slices inside breaks
		if (prevSlice?.hasBreak && slice.hasBreak) return false
		return false
	}

	slices.sort((a, b) => a.date.diff(b.date))
	// remove empty gaps in slices
	const compactedSlices = []
	for (const [index, slice] of slices.entries()) {
		if (sliceShouldDisplay(slice, index)) {
			compactedSlices.push(slice)
			continue
		}
		// make the previous slice a gap slice if this one would be the first to be removed
		// but only if it isn't the start of the day
		const prevSlice = slices[index - 1]
		if (sliceShouldDisplay(prevSlice, index - 1) && !prevSlice.datebreak) {
			prevSlice.gap = true
		}
	}
	// Only count slice as gap if it is longer than the base interval
	compactedSlices.forEach((slice, index) => {
		if (slice.gap && index < compactedSlices.length - 1) {
			if (compactedSlices[index + 1].date.diff(slice.date, 'minutes') <= minimumSliceMins) slice.gap = false
		}
	})
	// remove gap at the end of the schedule
	if (compactedSlices[compactedSlices.length - 1]?.gap) compactedSlices.pop()
	const visibleSlices = compactedSlices.filter(slice => keepScheduleSlice(slice, occupiedDays, timezone))
	for (let i = 0; i < visibleSlices.length; i++) {
		const next = visibleSlices[i + 1]
		visibleSlices[i].dayEnd = Boolean(next?.datebreak || !next)
	}
	return visibleSlices
}

export function getVisibleTimeslices (timeslices, timeDensityMinutes = 30, timezone = null) {
	const minimumSliceMins = timeDensityMinutes || 30
	return (timeslices || []).filter(slice => {
		const zoned = timezone ? slice.date.clone().tz(timezone) : slice.date
		return zoned.minute() % minimumSliceMins === 0
	})
}

export function buildGridTemplateRows (timeslices, { density = 'default', timeDensityMinutes = 30 } = {}) {
	const scale = density === 'compact' ? 0.65 : density === 'comfortable' ? 1.4 : 1
	const minimumSliceMins = timeDensityMinutes || 30
	const baseSliceHeight = 60 * (minimumSliceMins / 30)
	return (timeslices || []).map((slice, index) => {
		const next = timeslices[index + 1]
		let height = baseSliceHeight
		if (slice.gap) {
			height = 56 * (minimumSliceMins / 30)
		} else if (slice.datebreak) {
			height = 36 * (minimumSliceMins / 30)
		} else if (next) {
			height = Math.min(baseSliceHeight, next.date.diff(slice.date, 'minutes') * 2)
		}
		height = Math.round(height * scale)
		return `[${slice.name}] minmax(${height}px, auto)`
	}).join(' ')
}

export function getSliceLabel (slice, timezone) {
	const date = timezone ? slice.date.clone().tz(timezone) : slice.date
	if (slice.datebreak) {
		return date.format('ddd') + '\n' + date.format('D MMM')
	}
	return date.format('h:mm A')
}
