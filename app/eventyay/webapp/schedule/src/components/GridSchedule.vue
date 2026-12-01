<template lang="pug">
.c-grid-schedule(:class="[('density-' + density), { 'is-shift-mode': isShiftMode }]")
	.sticky-header
		.rooms-bar(ref="roomsBar")
			.rooms-inner(:style="roomsBarStyle")
				.room
				.room(v-for="(room, index) of rooms", :key="room.id || index", :style="isShiftMode ? getRoomHeaderStyle(room) : {}")
					span.room-name(:title="getLocalizedString(room.name)") {{ getLocalizedString(room.name) }}
					span.room-description(v-if="getLocalizedString(room.description)", @mouseenter="showRoomTooltip($event, room)", @mouseleave="hideRoomTooltip") ?
				.room(v-if="hasSessionsWithoutRoom") no location
		.room-tooltip(v-if="roomTooltip.visible", :style="roomTooltipStyle") {{ roomTooltip.text }}
		.custom-scrollbar(ref="customScrollbar", v-show="scrollThumbWidth > 0 && scrollThumbWidth < 100")
			.scroll-track(ref="scrollTrack", @mousedown="onTrackClick")
				.scroll-thumb(ref="scrollThumb", :style="{'width': scrollThumbWidth + '%', 'left': scrollThumbLeft + '%'}", @mousedown.stop="onThumbMousedown")
	.grid-viewport(ref="gridViewport", @scroll="onViewportScroll")
		.grid(:style="gridStyle")
			template(v-for="slice of visibleTimeslices")
				.timeslice(:ref="slice.name", :class="getSliceClasses(slice)", :data-slice-day="slice.date.clone().tz(timezone).format('YYYY-MM-DD')", :style="getSliceStyle(slice)")
					span.timeslice-label {{ getSliceLabel(slice) }}
					span.gap-dots(v-if="slice.gap", aria-hidden="true")
						span.dot
						span.dot
						span.dot
				.timeline(:class="getSliceClasses(slice)", :style="getTimelineStyle(slice)")
			.now(v-if="nowSlice", ref="now", :style="nowLineStyle")
				.now-arrow
					svg(viewBox="0 0 10 10", :title="nowHoverTime")
						path(d="M 0 0 L 10 5 L 0 10 z")
			template(v-for="session of breakGrouping.renderedSessions")
				component(
					:is="SessionComponent",
					v-if="isProperSession(session)",
					:session="session",
					:now="now",
					:locale="locale",
					:timezone="timezone",
					:style="getSessionStyle(session)",
					:showAbstract="false", :showRoom="false",
					:showSessionType="true",
					:showFavCount="showFavCount",
					:faved="favSet.has(session.id)",
					:hasAmPm="hasAmPm",
					:onHomeServer="onHomeServer",
					@fav="$emit('fav', session.id)",
					@unfav="$emit('unfav', session.id)"
				)
				grid-break(
					v-else,
					:session="session",
					:timezone="timezone",
					:hasAmPm="hasAmPm",
					:style="getSessionStyle(session)"
				)
	.print-grids
		template(v-for="(chunkLayout, chunkIdx) of printChunkLayouts", :key="chunkIdx")
			.print-chunk
				.print-rooms-bar(:style="{'--total-rooms': chunkLayout.chunk.length}")
					.room
					.room(v-for="(room, index) of chunkLayout.chunk", :key="room.id || index")
						span.room-name {{ getLocalizedString(room.name) }}
				.print-grid(:style="getPrintChunkGridStyle(chunkLayout.chunk, chunkLayout.rawSessions)")
					template(v-for="slice of visibleTimeslices")
						.timeslice(:class="getSliceClasses(slice)", :style="getSliceStyle(slice)")
							span.timeslice-label {{ getSliceLabel(slice) }}
							span.gap-dots(v-if="slice.gap", aria-hidden="true")
								span.dot
								span.dot
								span.dot
						.timeline(:class="getSliceClasses(slice)", :style="getTimelineStyle(slice)")
					template(v-for="session of chunkLayout.renderedSessions")
						component(
							:is="SessionComponent",
							v-if="isProperSession(session)",
							:session="session",
							:now="now",
							:locale="locale",
							:timezone="timezone",
							:style="getChunkSessionStyle(session, chunkLayout.chunk, chunkLayout.groupByLead)",
							:showAbstract="false", :showRoom="false",
							:showSessionType="true",
							:showFavCount="showFavCount",
							:faved="favSet.has(session.id)",
							:hasAmPm="hasAmPm",
							:onHomeServer="onHomeServer",
							@fav="$emit('fav', session.id)",
							@unfav="$emit('unfav', session.id)"
						)
						grid-break(
							v-else,
							:session="session",
							:timezone="timezone",
							:hasAmPm="hasAmPm",
							:style="getChunkSessionStyle(session, chunkLayout.chunk, chunkLayout.groupByLead)"
						)
</template>
<script>
// TODO
// - handle click on already selected day (needs some buntpapier hacking)
// - optionally only show venueless rooms
import moment from 'moment-timezone'
import TalkSession from './Session'
import ShiftSession from '../teamshifts-adapter/Session.vue'
import GridBreak from './GridBreak'
import { getLocalizedString, daysOccupiedBySession, isDocumentScroller, readScrollOffset, writeScrollOffset, runWithoutSmoothScroll, bindPassiveScroll, shouldAutoScrollSchedule } from '../utils'
import { isShiftSchedule, computeShiftOverlapPlacement, computeShiftColumnLayout, buildShiftGridTemplateColumns } from '../teamshifts-adapter'

const getSliceName = function (date) {
	return `slice-${date.format('MM-DD-HH-mm')}`
}

const sliceDayKey = function (date, timezone) {
	const zoned = timezone ? date.clone().tz(timezone) : date.clone()
	return zoned.format('YYYY-MM-DD')
}

const keepScheduleSlice = function (slice, occupiedDays, timezone) {
	if (!slice || !occupiedDays?.size) return true
	if (occupiedDays.has(sliceDayKey(slice.date, timezone))) return true
	return Boolean(slice.hasEnd)
}

const scheduleDayShowsCurrentTime = function (now, occupiedDays, timezone) {
	if (!now || !occupiedDays?.size) return true
	return occupiedDays.has(sliceDayKey(now, timezone))
}

const getBreakTitleKey = function (title) {
	if (typeof title === 'string') return JSON.stringify([['en', title]])
	if (title && typeof title === 'object') {
		const entries = Object.entries(title)
			.filter(([, value]) => value != null && String(value) !== '')
			.map(([lang, value]) => [lang, String(value)])
			.sort(([a], [b]) => a.localeCompare(b))
		return JSON.stringify(entries)
	}
	return ''
}

const getBreakSignature = function (session) {
	if (!session || session.id || !session.room || !session.start || !session.end) {
		return null
	}
	return `${session.start.valueOf()}|${session.end.valueOf()}|${getBreakTitleKey(session.title)}`
}

// Merge identical breaks across adjacent room columns into a single spanning item.
const groupContiguousBreaks = function (sessions, rooms, isShiftMode) {
	const groupByLead = new Map()
	const list = sessions || []
	if (isShiftMode || !rooms?.length) {
		return { renderedSessions: list, groupByLead }
	}

	const roomIndexByRoom = new Map()
	rooms.forEach((room, index) => roomIndexByRoom.set(room, index))

	const breaksByRoom = new Map()
	for (const session of list) {
		if (!getBreakSignature(session) || !roomIndexByRoom.has(session.room)) continue
		const bucket = breaksByRoom.get(session.room)
		if (bucket) bucket.push(session)
		else breaksByRoom.set(session.room, [session])
	}

	const consumed = new Set()
	const memberSet = new Set()

	for (let roomIdx = 0; roomIdx < rooms.length; roomIdx++) {
		const room = rooms[roomIdx]
		const roomBreaks = breaksByRoom.get(room)
		if (!roomBreaks) continue
		for (const session of roomBreaks) {
			if (consumed.has(session)) continue
			const signature = getBreakSignature(session)
			if (!signature) continue

			const groupSessions = [session]
			const groupRooms = [room]

			for (let nextIdx = roomIdx + 1; nextIdx < rooms.length; nextIdx++) {
				const nextRoom = rooms[nextIdx]
				const nextBreaks = breaksByRoom.get(nextRoom)
				const match = nextBreaks?.find(
					candidate => !consumed.has(candidate) && getBreakSignature(candidate) === signature
				)
				if (!match) break
				consumed.add(match)
				groupSessions.push(match)
				groupRooms.push(nextRoom)
			}

			consumed.add(session)
			const group = {
				sessions: groupSessions,
				rooms: groupRooms,
				startRoomIndex: roomIdx,
				endRoomIndex: roomIdx + groupRooms.length - 1,
			}
			groupByLead.set(session, group)
			for (const member of groupSessions) {
				memberSet.add(member)
			}
		}
	}

	const renderedSessions = list.filter(
		session => !memberSet.has(session) || groupByLead.has(session)
	)
	return { renderedSessions, groupByLead }
}

const computeSliceRows = function (timeslices, sessions, density, timeDensityMinutes) {
	const scale = density === 'compact' ? 0.65 : density === 'comfortable' ? 1.4 : 1
	const step = timeDensityMinutes || 30
	const baseSliceHeight = Math.round(120 * (step / 30) * scale)
	const shortRowMin = density === 'compact' ? 26 : density === 'comfortable' ? 42 : 34

	const shortSingleSliceIndices = new Set()
	for (let i = 0; i < timeslices.length; i++) {
		const curr = timeslices[i]
		const next = timeslices[i + 1]
		if (!next || curr.gap || curr.datebreak) continue
		const sliceMins = next.date.diff(curr.date, 'minutes')
		if (sliceMins <= 0 || sliceMins >= step) continue
		const currMs = curr.date.valueOf()
		const nextMs = next.date.valueOf()
		const hasSingleSliceSession = (sessions || []).some(
			s => s.start && s.end && s.start.valueOf() >= currMs && s.end.valueOf() <= nextMs && s.end.diff(s.start, 'minutes') <= 15
		)
		if (hasSingleSliceSession) {
			shortSingleSliceIndices.add(i)
		}
	}

	const sliceHeights = timeslices.map((slice, index) => {
		if (slice.gap) return Math.round(56 * (step / 30) * scale)
		if (slice.datebreak) return Math.round(52 * scale)
		const isStepAligned = slice.date.minute() % step === 0
		const labelMin = isStepAligned ? Math.round(36 * scale) : 0
		const next = timeslices[index + 1]
		const minutes = next ? next.date.diff(slice.date, 'minutes') : step
		const proportional = minutes > 0 && minutes < step ? Math.round(baseSliceHeight * (minutes / step)) : baseSliceHeight
		const minNeeded = shortSingleSliceIndices.has(index) ? Math.max(proportional, shortRowMin) : proportional
		return Math.max(minNeeded, labelMin)
	})

	// Keep step intervals (e.g., 30 min) uniform when an early sub-slice expands for a short pill.
	for (let i = 0; i < timeslices.length - 1; i++) {
		if (!shortSingleSliceIndices.has(i)) continue
		const curr = timeslices[i]
		const next = timeslices[i + 1]
		if (curr.gap || curr.datebreak || next.gap || next.datebreak || next.date.minute() % step === 0) continue
		const following = timeslices[i + 2]
		const currMins = next.date.diff(curr.date, 'minutes')
		const nextMins = following ? following.date.diff(next.date, 'minutes') : 0
		if (currMins <= 0 || nextMins <= 0 || currMins + nextMins > step) continue
		const targetCombined = Math.round(baseSliceHeight * ((currMins + nextMins) / step))
		const excess = sliceHeights[i] + sliceHeights[i + 1] - targetCombined
		if (excess > 0) {
			const floorNext = shortSingleSliceIndices.has(i + 1) ? shortRowMin : Math.round(24 * scale)
			sliceHeights[i + 1] = Math.max(floorNext, sliceHeights[i + 1] - excess)
		}
	}

	return timeslices.map((slice, index) => `[${slice.name}] minmax(${sliceHeights[index]}px, auto)`).join(' ')
}

export default {
	components: { TalkSession, ShiftSession, GridBreak },
	props: {
		sessions: Array,
		rooms: Array,
		favs: {
			type: Array,
			default () {
				return []
			}
		},
		currentDay: String,
		forceScrollDay: { type: Number, default: 0 },
		pendingGoToNow: { type: Boolean, default: false },
		now: Object,
		timezone: String,
		locale: String,
		hasAmPm: Boolean,
		scrollParent: Element,
		onHomeServer: Boolean,
		showFavCount: {
			type: Boolean,
			default: false
		},
		disableAutoScroll: Boolean,
		density: {
			type: String,
			default: 'default'
		},
		timeDensityMinutes: {
			type: Number,
			default: 30
		}
	},
	inject: {
		scheduleData: { default: null },
		translationMessages: { default: () => ({}) }
	},
	data () {
		return {
			getLocalizedString,
			scrollContentWidth: 0,
			scrollThumbWidth: 100,
			scrollThumbLeft: 0,
			_scrollDayUpdate: false,
			_scrollSource: null,
			_thumbDrag: null,
			roomTooltip: { visible: false, text: '', x: 0, y: 0 }
		}
	},
	computed: {
		SessionComponent () {
			const data = this.scheduleData?.value ?? this.scheduleData
			return isShiftSchedule(data) ? ShiftSession : TalkSession
		},
		isShiftMode () {
			const data = this.scheduleData?.value ?? this.scheduleData
			return isShiftSchedule(data)
		},
		favSet () {
			return new Set(this.favs || [])
		},
		roomsBarStyle () {
			if (this.isShiftMode) {
				return {
					'grid-template-columns': buildShiftGridTemplateColumns(this.rooms, this.sessions, this.shiftMinColWidth, this.shiftTimeColWidth),
					'min-width': this.scrollContentWidth ? (this.scrollContentWidth + 'px') : null,
				}
			}
			return {
				'--total-rooms': this.rooms.length,
				'min-width': this.scrollContentWidth ? (this.scrollContentWidth + 'px') : null,
			}
		},
		shiftMinColWidth () {
			return '420px'
		},
		shiftTimeColWidth () {
			if (this.density === 'compact') return '60px'
			if (this.density === 'comfortable') return '96px'
			return '78px'
		},
		shiftColumnLayout () {
			if (!this.isShiftMode) return new Map()
			return computeShiftColumnLayout(this.rooms, this.sessions)
		},
		roomIndexLookup () {
			const m = new Map()
			this.rooms.forEach((room, i) => m.set(room, i))
			return m
		},
		nowHoverTime () {
			if (!this.now || !this.timezone) return ''
			const zonedNow = this.now.clone().tz(this.timezone)
			return this.hasAmPm ? zonedNow.format('h:mm A') : zonedNow.format('HH:mm')
		},
		nowLineStyle () {
			if (!this.nowSlice) return null
			return {
				'grid-row': this.nowSlice.slice.name,
				'grid-column': '1 / -1',
				'--offset': this.nowSlice.offset,
			}
		},
		occupiedDayKeys () {
			const days = new Set()
			for (const session of this.sessions || []) {
				for (const day of daysOccupiedBySession(session, this.timezone)) days.add(day)
			}
			return days
		},
		sessionDayKeys () {
			const tz = this.timezone
			const days = []
			const seen = new Set()
			for (const session of this.sessions || []) {
				if (!session.start) continue
				const start = session.start.clone ? session.start.clone() : moment(session.start)
				const day = (tz ? start.tz(tz) : start).format('YYYY-MM-DD')
				if (seen.has(day)) continue
				seen.add(day)
				days.push(day)
			}
			days.sort()
			return days
		},
		visibleSessionDays () {
			const days = this.sessionDayKeys
			if (!days.length || this.isShiftMode || !this.currentDay) return new Set(days)
			const idx = days.indexOf(this.currentDay)
			if (idx < 0) return new Set(days)
			const windowDays = new Set()
			for (let i = Math.max(0, idx - 1); i <= Math.min(days.length - 1, idx + 1); i++) {
				windowDays.add(days[i])
			}
			return windowDays
		},
		gridSessions () {
			if (this.isShiftMode || !this.currentDay) return this.sessions
			const windowDays = this.visibleSessionDays
			if (!windowDays.size) return this.sessions
			const tz = this.timezone
			return this.sessions.filter(session => {
				if (!session.start) return false
				const start = session.start.clone ? session.start.clone() : moment(session.start)
				return windowDays.has((tz ? start.tz(tz) : start).format('YYYY-MM-DD'))
			})
		},
		breakGrouping () {
			return groupContiguousBreaks(this.gridSessions, this.rooms, this.isShiftMode)
		},
		hasSessionsWithoutRoom () {
			return this.gridSessions.some(s => this.isProperSession(s) && !s.room)
		},
		printRoomChunks () {
			const chunkSize = 4
			const chunks = []
			for (let i = 0; i < this.rooms.length; i += chunkSize) {
				chunks.push(this.rooms.slice(i, i + chunkSize))
			}
			return chunks.length ? chunks : [this.rooms]
		},
		printChunkLayouts () {
			return this.printRoomChunks.map(chunk => {
				const rawSessions = this.getChunkSessions(chunk)
				const { renderedSessions, groupByLead } = groupContiguousBreaks(rawSessions, chunk, false)
				return {
					chunk,
					rawSessions,
					renderedSessions,
					groupByLead,
				}
			})
		},
		timeslices () {
			const minimumSliceMins = this.timeDensityMinutes || 30
			const slices = []
			const slicesLookup = {}
			const pushSlice = function (date, {hasSession = false, hasBreak = false, hasStart = false, hasEnd = false} = {}) {
				const name = getSliceName(date)
				let slice = slicesLookup[name]
				if (slice) {
					slice.hasSession = slice.hasSession || hasSession
					slice.hasBreak = slice.hasBreak || hasBreak
					slice.hasStart = slice.hasStart || hasStart
					slice.hasEnd = slice.hasEnd || hasEnd
				} else {
					slice = {
						date,
						name,
						hasSession,
						hasBreak,
						hasStart,
						hasEnd,
						datebreak: date.valueOf() === date.clone().startOf('day').valueOf()
					}
					slices.push(slice)
					slicesLookup[name] = slice
				}
			}
			const fillHalfHours = function (start, end, {hasSession, hasBreak} = {}) {
				// fill to the nearest half hour, then each half hour, then fill to end
				let mins = end.diff(start, 'minutes')
				const startingMins = minimumSliceMins - start.minute() % minimumSliceMins
				// buffer slices because we need to remove hasSession from the last one
				const halfHourSlices = []
				if (startingMins) {
					halfHourSlices.push(start.clone().add(startingMins, 'minutes'))
					mins -= startingMins
				}
				const endingMins = end.minute() % minimumSliceMins
				for (let i = 1; i <= mins / minimumSliceMins; i++) {
					halfHourSlices.push(start.clone().add(startingMins + minimumSliceMins * i, 'minutes'))
				}

				if (endingMins) {
					halfHourSlices.push(end.clone().subtract(endingMins, 'minutes'))
				}

				// last slice is actually just after the end of the session and has no session
				const lastSlice = halfHourSlices.pop()
				halfHourSlices.forEach(slice => pushSlice(slice, {hasSession, hasBreak}))
				pushSlice(lastSlice)
			}
			for (const session of this.sessions) {
				const lastSlice = slices[slices.length - 1]
				// gap to last slice
				if (!lastSlice) {
					pushSlice(session.start.clone().startOf('day'))
				} else if (session.start.isAfter(lastSlice.date)) {
					fillHalfHours(lastSlice.date, session.start)
				}

				const isProper = this.isProperSession(session)
				// add start and end slices for the session itself
				pushSlice(session.start, {hasSession: isProper, hasBreak: !isProper, hasStart: true})
				pushSlice(session.end, {hasEnd: true})
				// add half hour slices between a session
				fillHalfHours(session.start, session.end, {hasSession: isProper, hasBreak: !isProper})
			}

			const sliceIsFraction = function (slice) {
				if (!slice) return
				return slice.date.minute() % minimumSliceMins !== 0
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
			const occupiedDays = this.occupiedDayKeys
			const visibleSlices = compactedSlices.filter(slice => keepScheduleSlice(slice, occupiedDays, this.timezone))
			for (let i = 0; i < visibleSlices.length; i++) {
				const next = visibleSlices[i + 1]
				visibleSlices[i].dayEnd = Boolean(next?.datebreak || !next)
			}
			return visibleSlices
		},
		visibleTimeslices () {
			const minimumSliceMins = this.timeDensityMinutes || 30
			return this.timeslices.filter(slice => slice.date.minute() % minimumSliceMins === 0)
		},
		gridStyle () {
			const rows = computeSliceRows(this.timeslices, this.gridSessions, this.density, this.timeDensityMinutes)
			if (this.isShiftMode) {
				return {
					'grid-template-columns': buildShiftGridTemplateColumns(this.rooms, this.sessions, this.shiftMinColWidth, this.shiftTimeColWidth),
					'grid-template-rows': rows,
				}
			}
			return {
				'--total-rooms': this.rooms.length,
				'grid-template-rows': rows
			}
		},
		nowSlice () {
			if (!this.now || !scheduleDayShowsCurrentTime(this.now, this.occupiedDayKeys, this.timezone)) return null
			const minimumSliceMins = this.timeDensityMinutes || 30
			let slice
			let sliceIdx = -1
			for (let i = 0; i < this.timeslices.length; i++) {
				const s = this.timeslices[i]
				if (this.now.isBefore(s.date)) break
				slice = s
				sliceIdx = i
			}
			if (slice) {
				const nextSlice = this.timeslices[sliceIdx + 1]
				if (!nextSlice) return null
				// is on daybreak
				if (nextSlice.date.diff(slice.date, 'minutes') > minimumSliceMins) return {
					slice: nextSlice,
					offset: 0,
					onDaybreak: true
				}
				return {
					slice,
					offset: this.now.diff(slice.date, 'minutes') / nextSlice.date.diff(slice.date, 'minutes')
				}
			}
			return null
		},
		roomTooltipStyle () {
			return {
				left: this.roomTooltip.x + 'px',
				top: this.roomTooltip.y + 'px'
			}
		}
	},
	watch: {
		timeslices () {
			this.$nextTick(() => this.commitScrolledDay())
		},
		currentDay (day) {
			// Only scroll when triggered by toolbar click, not by scroll-based observer
			if (this._scrollDayUpdate) {
				this._scrollDayUpdate = false
				return
			}
			if (this.pendingGoToNow || this._initialAutoScrollActive) {
				return
			}
			this.scrollToDayStart(day)
		},
		forceScrollDay () {
			if (this.pendingGoToNow || this._initialAutoScrollActive) {
				return
			}
			this.scrollToDayStart(this.currentDay)
		},
		scrollParent () {
			this.rebindDayTracking()
		}
	},
	async mounted () {
		const fragment = (window.location.hash || '').slice(1)
		const autoScroll = (shouldAutoScrollSchedule({
			disableAutoScroll: this.disableAutoScroll,
			fragment,
			currentDay: this.currentDay,
			now: this.now,
			timezone: this.timezone
		}) || this.pendingGoToNow) && scheduleDayShowsCurrentTime(this.now, this.occupiedDayKeys, this.timezone)
		this.rebindDayTracking()
		await this.$nextTick()
		this.initScrollSync()
		if (!autoScroll) return
		this._initialAutoScrollActive = true
		if (this._initialAutoScrollTimer) clearTimeout(this._initialAutoScrollTimer)
		this._initialAutoScrollTimer = setTimeout(() => {
			this._initialAutoScrollActive = false
		}, 1000)
		await new Promise(resolve => requestAnimationFrame(resolve))
		this.scrollToNow({ smooth: false })
	},
	beforeUnmount () {
		if (this._initialAutoScrollTimer) clearTimeout(this._initialAutoScrollTimer)
		this._initialAutoScrollActive = false
		this._scrollGeneration = (this._scrollGeneration || 0) + 1
		if (this._scrollAnim) cancelAnimationFrame(this._scrollAnim)
		this._scrollAnim = null
		const scroller = isDocumentScroller(this.scrollParent) ? document.documentElement : this.scrollParent
		if (scroller?.style) scroller.style.scrollBehavior = ''
		this.unbindDayTracking()
		if (this._gridResizeObserver) {
			this._gridResizeObserver.disconnect()
		}
	},
	methods: {
		isProperSession (session) {
			// breaks and such don't have ids
			return !!session.id
		},
		getRoomHeaderStyle (room) {
			const layout = this.shiftColumnLayout.get(room?.id ?? room)
			if (!layout) return {}
			return {
				'grid-column': `${layout.colStart} / ${layout.colStart + layout.colSpan}`,
			}
		},
		getChunkSessions (chunkRooms) {
			const chunkSet = new Set(chunkRooms)
			return this.sessions.filter(s => {
				if (!this.isProperSession(s)) {
					return !s.room || chunkSet.has(s.room)
				}
				return chunkSet.has(s.room)
			})
		},
		getChunkSessionStyle (session, chunkRooms, groupByLead = null) {
			const gridRow = `${getSliceName(session.start)} / ${getSliceName(session.end)}`
			const group = groupByLead?.get(session)
			if (group && group.rooms.length > 1) {
				return {
					'grid-row': gridRow,
					'grid-column': `${group.startRoomIndex + 2} / ${group.endRoomIndex + 3}`,
				}
			}
			const roomIndex = chunkRooms.indexOf(session.room)
			if (roomIndex > -1) {
				return { 'grid-row': gridRow, 'grid-column': roomIndex + 2 }
			}
			return { 'grid-row': gridRow, 'grid-column': `2 / ${chunkRooms.length + 2}` }
		},
		getPrintChunkGridStyle (chunk, chunkSessions = null) {
			const sessionsForChunk = chunkSessions || this.getChunkSessions(chunk)
			return {
				'--total-rooms': chunk.length,
				'grid-template-rows': computeSliceRows(this.timeslices, sessionsForChunk, 'default', this.timeDensityMinutes),
			}
		},
		getSessionStyle (session) {
			const group = this.breakGrouping.groupByLead.get(session)
			if (group && group.rooms.length > 1) {
				return {
					'grid-row': `${getSliceName(session.start)} / ${getSliceName(session.end)}`,
					'grid-column': `${group.startRoomIndex + 2} / ${group.endRoomIndex + 3}`,
				}
			}
			const roomIndex = this.roomIndexLookup.has(session.room) ? this.roomIndexLookup.get(session.room) : -1
			const data = this.scheduleData?.value ?? this.scheduleData
			if (isShiftSchedule(data) && session.start && session.end) {
				const placement = computeShiftOverlapPlacement(session, this.sessions, this.shiftColumnLayout)
				if (placement) {
					return {
						'grid-row': placement.gridRow,
						'grid-column': placement.gridColumn,
					}
				}
				const layout = this.shiftColumnLayout.get(session.room?.id ?? session.room)
				const col = layout ? layout.colStart : (roomIndex > -1 ? roomIndex + 2 : null)
				return {
					'grid-row': `${getSliceName(session.start)} / ${getSliceName(session.end)}`,
					'grid-column': col,
				}
			}
			if (roomIndex === -1 && !session.room) {
				if (!this.isProperSession(session) && this.rooms.length > 0) {
					return {
						'grid-row': `${getSliceName(session.start)} / ${getSliceName(session.end)}`,
						'grid-column': `2 / ${this.rooms.length + 2}`,
					}
				}
				if (this.isProperSession(session)) {
					return {
						'grid-row': `${getSliceName(session.start)} / ${getSliceName(session.end)}`,
						'grid-column': this.rooms.length + 2,
					}
				}
			}
			return {
				'grid-row': `${getSliceName(session.start)} / ${getSliceName(session.end)}`,
				'grid-column': roomIndex > -1 ? roomIndex + 2 : null
			}
		},
		getStickyHeaderClearance () {
			const stickyHeader = this.$el.querySelector('.sticky-header')
			const scheduleRoot = this.$el.closest('.pretalx-schedule') || this.$el.closest('.c-schedule-view')
			const toolbar = scheduleRoot?.querySelector('.c-schedule-toolbar')
			let stickyTopOffset = 40
			if (scheduleRoot) {
				const parsed = parseFloat(getComputedStyle(scheduleRoot).getPropertyValue('--pretalx-sticky-top-offset'))
				if (Number.isFinite(parsed)) stickyTopOffset = parsed
			}
			let toolbarHeight = 0
			if (toolbar) {
				toolbarHeight = toolbar.getBoundingClientRect().height
			} else if (scheduleRoot) {
				const parsed = parseFloat(getComputedStyle(scheduleRoot).getPropertyValue('--pretalx-toolbar-height'))
				toolbarHeight = Number.isFinite(parsed) ? parsed : 0
			}
			const stickyHeaderHeight = stickyHeader ? stickyHeader.getBoundingClientRect().height : 0
			let versionWarning = 0
			if (scheduleRoot) {
				const vh = parseFloat(getComputedStyle(scheduleRoot).getPropertyValue('--pretalx-version-warning-height'))
				versionWarning = Number.isFinite(vh) ? vh : 0
			}
			return stickyTopOffset + toolbarHeight + stickyHeaderHeight + versionWarning + 6
		},
		getScrolledDay () {
			// go through all timeslices, on the first one that is actually visible in current scroll, return its date
			for (const slice of this.timeslices) {
				const el = this.$refs[slice.name]?.[0]
				if (!el) continue
				const rect = el.getBoundingClientRect()
				// only count as visible if at least 100px are visible
				const buffer = 100
				if (rect.top + buffer < window.innerHeight && rect.bottom - buffer > 0) {
					return slice.date
				}
			}
		},
		getSliceClasses (slice) {
			return {
				datebreak: slice.datebreak,
				gap: slice.gap,
				'day-end': slice.dayEnd
			}
		},
		getSliceStyle (slice) {
			return {'grid-area': `${slice.name} / 1 / auto / auto`}
		},
		getTimelineStyle (slice) {
			if (slice.datebreak || slice.gap) {
				return {
					'grid-row': slice.name,
					'grid-column': '1 / -1',
				}
			}
			return {'grid-area': `${slice.name} / 1 / auto / auto`}
		},
		getSliceLabel (slice) {
			if (slice.datebreak) {
				const date = slice.date
				return date.format('ddd') + '\n' + date.format('D MMM')
			}
			return slice.date.clone().tz(this.timezone).format('h:mm A')
		},
		changeDay (day) {
			this._initialAutoScrollActive = false
			this.scrollToDayStart(day)
		},
		scrollElementIntoViewWithClearance (el, { smooth = false } = {}) {
			if (!el) return
			this._scrollGeneration = (this._scrollGeneration || 0) + 1
			if (this._scrollAnim) cancelAnimationFrame(this._scrollAnim)
			this._scrollAnim = null
			const clearance = this.getStickyHeaderClearance()
			const rect = el.getBoundingClientRect()
			const scrollEl = this.scrollParent
			const isWindowScroll = !scrollEl || scrollEl === document.documentElement || scrollEl === document.body
			const delta = isWindowScroll
				? rect.top - clearance
				: rect.top - scrollEl.getBoundingClientRect().top - clearance
			if (Math.abs(delta) < 2) return
			if (smooth) {
				this.animateScrollBy(delta)
			} else {
				runWithoutSmoothScroll(scrollEl, () => {
					if (!isWindowScroll) {
						scrollEl.scrollTop += delta
					} else {
						window.scrollBy({ top: delta })
					}
				})
			}
		},
		scrollToNow({ smooth = false } = {}) {
			this._scrollGeneration = (this._scrollGeneration || 0) + 1
			if (this._scrollAnim) cancelAnimationFrame(this._scrollAnim)
			this._scrollAnim = null
			if (this.$refs.now) {
				this.scrollElementIntoViewWithClearance(this.$refs.now, { smooth })
				return
			}
			if (!scheduleDayShowsCurrentTime(this.now, this.occupiedDayKeys, this.timezone)) return
			const slices = this.$el?.querySelectorAll('.grid-viewport .grid > .timeslice')
			const lastSlice = slices?.[slices.length - 1]
			if (lastSlice) {
				this.scrollElementIntoViewWithClearance(lastSlice, { smooth })
			}
		},
		toolbarBottomY () {
			const scheduleRoot = this.$el.closest('.pretalx-schedule') || this.$el.closest('.c-schedule-view')
			const toolbar = scheduleRoot?.querySelector('.c-schedule-toolbar')
			if (toolbar) return toolbar.getBoundingClientRect().bottom
			return isDocumentScroller(this.scrollParent) ? 0 : this.scrollParent.getBoundingClientRect().top
		},
		writeScrollTop (top) {
			writeScrollOffset(this.scrollParent, top)
		},
		animateScrollBy (delta, done) {
			const scrollEl = this.scrollParent
			const scroller = isDocumentScroller(scrollEl) ? document.documentElement : scrollEl
			const read = () => readScrollOffset(scrollEl)
			if (this._scrollAnim) cancelAnimationFrame(this._scrollAnim)
			const generation = (this._scrollGeneration || 0) + 1
			this._scrollGeneration = generation
			const start = read()
			const target = start + delta
			const reduceMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches
			const duration = reduceMotion || Math.abs(delta) < 2 ? 0 : 80
			const previous = scroller.style.scrollBehavior
			scroller.style.scrollBehavior = 'auto'
			const finish = () => {
				if (this._scrollGeneration !== generation) return
				scroller.style.scrollBehavior = previous
				this._scrollAnim = null
				if (done) done()
			}
			if (!duration) {
				this.writeScrollTop(target)
				finish()
				return
			}
			const startedAt = performance.now()
			const tick = (now) => {
				if (this._scrollGeneration !== generation) return
				const progress = Math.min(1, (now - startedAt) / duration)
				const eased = 1 - Math.pow(1 - progress, 3)
				this.writeScrollTop(start + (target - start) * eased)
				if (progress < 1) this._scrollAnim = requestAnimationFrame(tick)
				else finish()
			}
			this._scrollAnim = requestAnimationFrame(tick)
		},
		scrollToDayStart (day) {
			const dayStr = moment.isMoment(day) ? day.clone().tz(this.timezone).startOf('day').format('YYYY-MM-DD') : day
			const el = this.$el.querySelector(`.grid > .timeslice.datebreak[data-slice-day="${dayStr}"]`)
			if (!el) return
			const header = this.$el.querySelector('.sticky-header')
			const headerHeight = header ? header.offsetHeight : 0
			const gridTop = this.$el.getBoundingClientRect().top
			const breakTop = el.getBoundingClientRect().top
			// A grid that starts on this day must move fully under the toolbar.
			// Otherwise the previous day's room bar stays stuck on screen.
			const dayStartsGrid = breakTop - gridTop <= headerHeight + 8
			const anchorTop = dayStartsGrid ? gridTop : breakTop - headerHeight
			this._ignoreScrollDay = true
			this.animateScrollBy(anchorTop - this.toolbarBottomY(), () => {
				const drift = (dayStartsGrid ? this.$el.getBoundingClientRect().top : el.getBoundingClientRect().top - headerHeight) - this.toolbarBottomY()
				if (Math.abs(drift) > 12) this.writeScrollTop(readScrollOffset(this.scrollParent) + drift)
				this._ignoreScrollDay = false
				this.updateStickyHeader()
			})
		},
		updateStickyHeader () {
			if (!this.$el) return
			const line = this.readingLineY()
			const rect = this.$el.getBoundingClientRect()
			const header = this.$el.querySelector('.sticky-header')
			const headerTop = header ? header.getBoundingClientRect().top : rect.top
			const containsLine = rect.top <= line + 1 && rect.bottom >= line - 1
			// Hide only a room bar that is stuck over a different day's grid.
			const stuckOverAnotherDay = headerTop <= line + 2 && rect.top < line && !containsLine
			this.$el.classList.toggle('is-day-offscreen', stuckOverAnotherDay)
		},
		initScrollSync () {
			const viewport = this.$refs.gridViewport
			if (!viewport) return
			this.updateScrollbar()
			this._gridResizeObserver = new ResizeObserver(() => {
				this.updateScrollbar()
			})
			const grid = viewport.querySelector('.grid')
			if (grid) this._gridResizeObserver.observe(grid)
			setTimeout(() => this.updateScrollbar(), 200)
		},
		updateScrollbar () {
			const viewport = this.$refs.gridViewport
			if (!viewport) return
			this.scrollContentWidth = viewport.scrollWidth
			const ratio = viewport.clientWidth / viewport.scrollWidth
			this.scrollThumbWidth = Math.min(100, ratio * 100)
			const maxScroll = viewport.scrollWidth - viewport.clientWidth
			if (maxScroll > 0) {
				this.scrollThumbLeft = (viewport.scrollLeft / maxScroll) * (100 - this.scrollThumbWidth)
			} else {
				this.scrollThumbLeft = 0
			}
		},
		onViewportScroll () {
			if (this._scrollSource === 'thumb') return
			this._scrollSource = 'viewport'
			const viewport = this.$refs.gridViewport
			const roomsBar = this.$refs.roomsBar
			if (roomsBar) roomsBar.scrollLeft = viewport.scrollLeft
			this.updateScrollbar()
			requestAnimationFrame(() => { this._scrollSource = null })
		},
		onTrackClick (e) {
			const track = this.$refs.scrollTrack
			const viewport = this.$refs.gridViewport
			if (!track || !viewport) return
			const rect = track.getBoundingClientRect()
			const clickRatio = (e.clientX - rect.left) / rect.width
			const maxScroll = viewport.scrollWidth - viewport.clientWidth
			viewport.scrollLeft = clickRatio * maxScroll
			if (this.$refs.roomsBar) this.$refs.roomsBar.scrollLeft = viewport.scrollLeft
			this.updateScrollbar()
		},
		onThumbMousedown (e) {
			e.preventDefault()
			const track = this.$refs.scrollTrack
			const viewport = this.$refs.gridViewport
			if (!track || !viewport) return
			const trackRect = track.getBoundingClientRect()
			const startX = e.clientX
			const startScrollLeft = viewport.scrollLeft
			const maxScroll = viewport.scrollWidth - viewport.clientWidth
			const trackWidth = trackRect.width
			const thumbWidthPx = (this.scrollThumbWidth / 100) * trackWidth
			const scrollableTrack = trackWidth - thumbWidthPx

			const onMouseMove = (ev) => {
				this._scrollSource = 'thumb'
				const dx = ev.clientX - startX
				const scrollDelta = (dx / scrollableTrack) * maxScroll
				viewport.scrollLeft = startScrollLeft + scrollDelta
				if (this.$refs.roomsBar) this.$refs.roomsBar.scrollLeft = viewport.scrollLeft
				this.updateScrollbar()
			}
			const onMouseUp = () => {
				this._scrollSource = null
				document.removeEventListener('mousemove', onMouseMove)
				document.removeEventListener('mouseup', onMouseUp)
			}
			document.addEventListener('mousemove', onMouseMove)
			document.addEventListener('mouseup', onMouseUp)
		},
		rebindDayTracking () {
			this.unbindDayTracking()
			this._unbindDayScroll = bindPassiveScroll(this.scrollParent, () => {
				this.updateStickyHeader()
				this.commitScrolledDay()
			})
			this.$nextTick(() => {
				this.updateStickyHeader()
				this.commitScrolledDay()
			})
		},
		unbindDayTracking () {
			this._unbindDayScroll?.()
			this._unbindDayScroll = null
		},
		readingLineY () {
			const origin = isDocumentScroller(this.scrollParent) ? 0 : this.scrollParent.getBoundingClientRect().top
			return origin + this.getStickyHeaderClearance()
		},
		commitScrolledDay () {
			if (this._ignoreScrollDay || !this.$el) return
			// Days with different rooms are separate grids. An off-screen grid's
			// own heading lines up with its own header, so it must not vote.
			const line = this.readingLineY()
			const rect = this.$el.getBoundingClientRect()
			if (rect.bottom < line - 1 || rect.top > line + 1) return
			const breaks = [...this.$el.querySelectorAll('.grid > .timeslice.datebreak[data-slice-day]')]
			breaks.sort((a, b) => a.getBoundingClientRect().top - b.getBoundingClientRect().top)
			if (!breaks.length) return
			let dayStr = breaks[0].dataset.sliceDay
			for (const el of breaks) {
				if (el.getBoundingClientRect().top <= line + 1) dayStr = el.dataset.sliceDay
				else break
			}
			if (!dayStr || dayStr === this.currentDay) return
			this._scrollDayUpdate = true
			this.$emit('changeDay', moment.tz(dayStr, this.timezone).startOf('day'))
		},
		showRoomTooltip (event, room) {
			const rect = event.target.getBoundingClientRect()
			this.roomTooltip = {
				visible: true,
				text: getLocalizedString(room.description),
				x: rect.left + rect.width / 2,
				y: rect.bottom + 6
			}
		},
		hideRoomTooltip () {
			this.roomTooltip = { visible: false, text: '', x: 0, y: 0 }
		}
	}
}
</script>
<style lang="stylus">
.c-grid-schedule
	flex: auto
	background-color: $clr-grey-50
	--room-col-min: 320px
	&.is-shift-mode
		--room-col-min: 420px
	.sticky-header
		position: sticky
		top: calc(var(--pretalx-sticky-top-offset, 0px) + var(--pretalx-toolbar-height, 30px) + var(--pretalx-version-warning-height, 0px) - 1px)
		z-index: 25
		background-color: $clr-white
	&.is-day-offscreen
		.sticky-header
			visibility: hidden
	.rooms-bar
		overflow: hidden
		.rooms-inner
			display: grid
			grid-template-columns: 78px repeat(var(--total-rooms), minmax(var(--room-col-min), 1fr)) auto
			min-width: max(min-content, calc(78px + (var(--total-rooms) * var(--room-col-min)) + 60px))
			> .room
				display: flex
				justify-content: center
				align-items: center
				min-width: 0
				gap: 0.4em
				font-size: 18px
				background-color: $clr-white
				padding: 8px 4px
				.room-name
					min-width: 0
					overflow: hidden
					white-space: nowrap
					text-overflow: ellipsis
				.room-description
					display: inline-flex
					justify-content: center
					align-items: center
					border: 1px solid $clr-grey-400
					border-radius: 100%
					height: 1.1em
					width: 1.1em
					font-weight: bold
					font-size: 0.75em
					line-height: 1
					color: $clr-grey-500
					background: $clr-white
					margin-left: 0.4em
					cursor: pointer
					user-select: none
					flex-shrink: 0
	.room-tooltip
		position: fixed
		transform: translateX(-50%)
		background-color: rgba(0, 0, 0, 0.87)
		color: #fff
		padding: 6px 10px
		border-radius: 4px
		font-size: 13px
		line-height: 1.4
		max-width: 220px
		white-space: normal
		z-index: 1000
		pointer-events: none
	.custom-scrollbar
		padding: 0
		.scroll-track
			height: 3px
			background: rgba(0, 0, 0, 0.10)
			border-radius: 2px
			position: relative
			cursor: pointer
			.scroll-thumb
				position: absolute
				top: 50%
				transform: translateY(-50%)
				height: 5px
				background: var(--pretalx-clr-primary, #3b82f6)
				border-radius: 3px
				cursor: grab
				&:active
					cursor: grabbing
	.grid-viewport
		overflow-x: auto
		overflow-y: clip
		scrollbar-width: none
		&::-webkit-scrollbar
			display: none
		.grid
			display: grid
			grid-template-columns: 78px repeat(var(--total-rooms), minmax(var(--room-col-min), 1fr)) auto
			position: relative
			min-width: max(min-content, calc(78px + (var(--total-rooms) * var(--room-col-min)) + 60px))
	.grid, .print-grid
		> .c-linear-schedule-session, > .c-grid-schedule-break
			margin: 4px 8px
			min-width: 0
			min-height: 80px
			box-sizing: border-box
			&.short-session, &.short-break
				align-self: start
				min-height: 26px
				margin: 4px 8px
				.time-box
					width: auto
					min-width: 72px
					padding: 2px 10px
					flex-direction: row
					align-items: center
					justify-content: center
					gap: 4px
					.buffer
						display: none
					.start
						display: flex
						flex-direction: row
						align-items: baseline
						justify-content: center
						align-self: center
						gap: 4px
						width: auto
						margin-bottom: 0
						line-height: 1.2
						.clock
							display: flex
							flex-direction: row
							align-items: baseline
							gap: 3px
							max-width: none
						.time
							font-size: 13px
							line-height: 1.2
						.ampm
							font-size: 10px
							line-height: 1.2
							margin-top: 0
						.duration
							font-size: 11px
							line-height: 1.2
							margin-top: 0
					> .duration
						font-size: 11px
						line-height: 1.2
						margin-top: 0
				.info
					padding: 2px 8px
					flex-direction: row
					align-items: center
					gap: 8px
					min-height: 0
					overflow: hidden
					&.has-icons
						padding-right: 36px
					&.has-bottom-icons .bottom-info
						padding-right: 0
					.title
						font-size: 13px
						line-height: 1.2
						margin-bottom: 0
						display: block
						white-space: nowrap
						overflow: hidden
						text-overflow: ellipsis
						flex: 0 1 auto
					.session-type
						margin-bottom: 0
						flex-shrink: 0
					.speakers-row, .speakers
						font-size: 12px
						display: block
						white-space: nowrap
						overflow: hidden
						text-overflow: ellipsis
						flex: 0 1 auto
					.bottom-info
						flex: 0 1 auto
						align-items: center
						.track
							white-space: nowrap
					.session-bottom-icons
						position: static
						margin-left: auto
						.interpretation, .do_not_record
							width: 20px
							height: 20px
				&.has-fav-count .info.has-icons
					padding-right: 60px
				.fav-count
					top: 50%
					transform: translateY(-50%)
					right: 28px
				.session-icons
					top: 50%
					transform: translateY(-50%)
					.btn-fav-container
						margin-top: 0
						width: 24px
						height: 24px
				&.c-grid-schedule-break .info
					justify-content: center
					.title
						font-size: 13px
	.timeslice
		color: $clr-secondary-text-light
		padding: 0 6px
		overflow: visible
		white-space: nowrap
		position: sticky
		left: 0
		text-align: center
		background-color: $clr-grey-50
		border-top: 1px solid $clr-dividers-light
		z-index: 20
		.timeslice-label
			display: inline-block
			position: relative
			top: 0
			transform: translateY(-50%)
			background-color: $clr-grey-50
			padding: 0 4px
			line-height: 1.2
		&.datebreak
			font-weight: 700
			border-top: none
			border-bottom: none
			white-space: pre
			display: flex
			flex-direction: column
			justify-content: center
			align-items: center
			padding: 4px 4px 10px 4px
			font-size: 12px
			line-height: 1.3
			overflow: hidden
			max-height: 100%
			.timeslice-label
				position: static
				transform: none
				background-color: transparent
				padding: 0
				line-height: 1.3
		&.gap
			display: flex
			flex-direction: column
			align-items: center
			justify-content: flex-start
			padding: 0 6px
			.timeslice-label
				line-height: 1.2
			.gap-dots
				display: flex
				flex-direction: column
				align-items: center
				gap: 4px
				margin-top: 2px
				pointer-events: none
				.dot
					width: 4px
					height: 4px
					border-radius: 50%
					background-color: $clr-grey-700

	.timeline
		height: 1px
		background-color: $clr-dividers-light
		position: absolute
		width: 100%
		&.datebreak
			height: 2px
			background-color: $clr-grey-500
			z-index: 21
			top: 0
			left: 0
		&.gap
			height: 100%
			top: 0
			left: 0
			background: repeating-linear-gradient(-45deg, rgba(0, 0, 0, 0.02), rgba(0, 0, 0, 0.02) 10px, rgba(0, 0, 0, 0.045) 10px, rgba(0, 0, 0, 0.045) 20px)
			border-top: 1px solid $clr-dividers-light
			border-bottom: none
			pointer-events: none
			z-index: 1
	.now
		z-index: 22
		position: relative
		pointer-events: none
		&::before
			content: ''
			display: block
			height: 2px
			background-color: $clr-red
			position: absolute
			top: calc(var(--offset) * 100%)
			left: 0
			width: 100%
		.now-arrow
			position: sticky
			left: 2px
			height: 100%
			width: 0
			svg
				position: absolute
				top: calc(var(--offset) * 100% - 11px)
				height: 24px
				width: 24px
				fill: $clr-red
	.bunt-scrollbar-rail-wrapper-x, .bunt-scrollbar-rail-wrapper-y
		z-index: 30
	.print-grids
		display: none

.c-grid-schedule.density-compact
	.timeslice
		padding: 0 4px
		font-size: 12px
		&.datebreak
			padding: 4px 4px 8px 4px
		&.gap
			padding: 0 4px
			.gap-dots
				gap: 2.5px
				margin-top: 2px
				.dot
					width: 3px
					height: 3px
					background-color: $clr-grey-700
	.rooms-bar .rooms-inner > .room
		font-size: 14px
		padding: 4px 2px
	.grid, .print-grid
		> .c-linear-schedule-session, > .c-grid-schedule-break
			margin: 3px 3px
			min-height: 48px
			font-size: 12px
			&.short-session, &.short-break
				min-height: 20px
				margin: 3px 3px
				.time-box
					width: auto
					min-width: 56px
					padding: 1px 6px
					.start
						.time
							font-size: 12px
						.ampm
							font-size: 9px
						.duration
							font-size: 10px
					> .duration
						font-size: 10px
				.info
					padding: 1px 6px
					.title
						font-size: 12px
				&.c-grid-schedule-break .info .title
					font-size: 12px
	.grid
		grid-template-columns: 60px repeat(var(--total-rooms), minmax(var(--room-col-min), 1fr)) auto
	.rooms-inner
		grid-template-columns: 60px repeat(var(--total-rooms), minmax(var(--room-col-min), 1fr)) auto

.c-grid-schedule.density-comfortable
	.timeslice
		padding: 0 8px
		font-size: 15px
		&.datebreak
			padding: 6px 6px 12px 6px
		&.gap
			padding: 0 8px
			.gap-dots
				gap: 5px
				margin-top: 4px
				.dot
					width: 4.5px
					height: 4.5px
					background-color: $clr-grey-700
	.rooms-bar .rooms-inner > .room
		font-size: 20px
		padding: 12px 6px
	.grid, .print-grid
		> .c-linear-schedule-session, > .c-grid-schedule-break
			margin: 6px 9px
			min-height: 110px
			font-size: 15px
			&.short-session, &.short-break
				min-height: 30px
				margin: 6px 9px
				.time-box
					width: auto
					min-width: 78px
					padding: 2px 10px
					.start
						.time
							font-size: 14px
						.ampm
							font-size: 11px
						.duration
							font-size: 12px
					> .duration
						font-size: 12px
				.info
					padding: 2px 10px
					.title
						font-size: 15px
				&.c-grid-schedule-break .info .title
					font-size: 15px
	.grid
		grid-template-columns: 96px repeat(var(--total-rooms), minmax(var(--room-col-min), 1fr)) auto
	.rooms-inner
		grid-template-columns: 96px repeat(var(--total-rooms), minmax(var(--room-col-min), 1fr)) auto

@media (max-width: 900px)
	.c-grid-schedule
		--room-col-min: 260px

@media (max-width: 600px)
	.c-grid-schedule
		--room-col-min: 240px

@media print
	.c-grid-schedule
		.sticky-header
			display: none !important
		.grid-viewport
			display: none !important
		.print-grids
			display: block !important
			.print-chunk
				break-inside: avoid
				page-break-inside: avoid
				&:not(:last-child)
					page-break-after: always
				.print-rooms-bar
					display: grid
					grid-template-columns: 78px repeat(var(--total-rooms), 1fr) auto
					.room
						text-align: center
						font-size: 16px
						font-weight: 600
						padding: 8px 4px
						border-bottom: 2px solid #ccc
						min-width: 0
						.room-name
							display: block
							overflow: hidden
							white-space: nowrap
							text-overflow: ellipsis
				.print-grid
					display: grid
					grid-template-columns: 78px repeat(var(--total-rooms), 1fr) auto
					position: relative
					.c-grid-schedule-break
						.time-box
							-webkit-print-color-adjust: exact
							print-color-adjust: exact
							color-adjust: exact
						.info
							-webkit-print-color-adjust: exact
							print-color-adjust: exact
							color-adjust: exact
</style>
