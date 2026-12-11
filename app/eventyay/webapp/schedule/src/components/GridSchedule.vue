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
			template(v-for="session of gridSessions")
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
		template(v-for="(chunk, chunkIdx) of printChunks", :key="chunk.key || chunkIdx")
			.print-chunk
				.print-day-header(v-if="chunk.dayLabel") {{ chunk.dayLabel }}
				.print-rooms-bar(:style="{'--total-rooms': chunk.rooms.length}")
					.room
					.room(v-for="(room, index) of chunk.rooms", :key="room.id || index")
						span.room-name {{ getLocalizedString(room.name) }}
				template(v-for="(block, blockIdx) of chunk.blocks", :key="blockIdx")
					.print-grid(:style="block.gridStyle")
						template(v-for="slice of block.visibleTimeslices")
							.timeslice(:class="getSliceClasses(slice)", :style="getSliceStyle(slice)")
								span.timeslice-label {{ getSliceLabel(slice) }}
							.timeline(:class="getSliceClasses(slice)", :style="getTimelineStyle(slice)")
						template(v-for="session of block.sessions")
							component(
								:is="SessionComponent",
								v-if="isProperSession(session)",
								:session="session",
								:now="now",
								:locale="locale",
								:timezone="timezone",
								:style="getChunkSessionStyle(session, chunk.rooms)",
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
								:style="getChunkSessionStyle(session, chunk.rooms)"
							)
					.print-gap-row(v-if="block.gapSlice")
						.timeslice.gap
							span.timeslice-label {{ getSliceLabel(block.gapSlice) }}
							span.gap-dots(aria-hidden="true")
								span.dot
								span.dot
								span.dot
						.timeline.gap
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
		hasSessionsWithoutRoom () {
			return this.gridSessions.some(s => !s.room)
		},
		printChunks () {
			const chunkSize = 4
			const roomChunks = []
			for (let i = 0; i < this.rooms.length; i += chunkSize) {
				roomChunks.push(this.rooms.slice(i, i + chunkSize))
			}
			const effectiveRoomChunks = roomChunks.length ? roomChunks : [this.rooms]
			const tz = this.timezone
			const minimumSliceMins = this.timeDensityMinutes || 30
			const dayKeys = this.sessionDayKeys.length ? this.sessionDayKeys : [null]
			const chunks = []

			for (const dayKey of dayKeys) {
				const daySessions = dayKey
					? this.sessions.filter(s => {
						if (!s.start) return false
						const start = s.start.clone ? s.start.clone() : moment(s.start)
						return (tz ? start.tz(tz) : start).format('YYYY-MM-DD') === dayKey
					})
					: this.sessions
				if (dayKey && !daySessions.length) continue

				const rawDaySlices = dayKey
					? this.timeslices.filter(slice => {
						const d = tz ? slice.date.clone().tz(tz) : slice.date.clone()
						return d.format('YYYY-MM-DD') === dayKey
					})
					: this.timeslices
				const activeDaySlices = rawDaySlices
					.filter(slice => !slice.datebreak || slice.hasSession || slice.hasStart)
					.map((slice, idx, arr) => ({
						...slice,
						gap: (slice.dayEnd || idx === arr.length - 1) ? false : slice.gap
					}))
				const sliceGroups = []
				let currentGroupSlices = []
				for (const slice of activeDaySlices) {
					const isEmptyGap = slice.gap && !slice.hasBreak && !slice.hasStart
					if (isEmptyGap) {
						currentGroupSlices.push({ ...slice, gap: false, isBlockEnd: true })
						sliceGroups.push({ slices: currentGroupSlices, gapSlice: slice })
						currentGroupSlices = []
					} else {
						currentGroupSlices.push(slice.gap ? { ...slice, gap: false } : slice)
					}
				}
				if (currentGroupSlices.length) {
					sliceGroups.push({ slices: currentGroupSlices, gapSlice: null })
				}
				const dayMoment = dayKey
					? (tz ? moment.tz(dayKey, tz) : moment(dayKey))
					: null
				const dayLabel = dayMoment
					? dayMoment.clone().locale(this.locale || 'en').format('dddd, D MMMM')
					: ''

				for (let rIdx = 0; rIdx < effectiveRoomChunks.length; rIdx++) {
					const chunkRooms = effectiveRoomChunks[rIdx]
					const chunkSet = new Set(chunkRooms)
					const chunkSessions = daySessions.filter(s => {
						if (!this.isProperSession(s)) {
							return !s.room || chunkSet.has(s.room)
						}
						return chunkSet.has(s.room)
					})
					if (!chunkSessions.length) continue
					const blocks = sliceGroups.map((group, gIdx) => {
						const startMs = group.slices[0].date.valueOf()
						const nextGroup = sliceGroups[gIdx + 1]
						const endMs = nextGroup ? nextGroup.slices[0].date.valueOf() : Infinity
						const blockSessions = chunkSessions.filter(s => {
							const sMs = s.start ? s.start.valueOf() : 0
							return sMs >= startMs && sMs < endMs
						})
						const blockVisibleSlices = group.slices.filter(slice =>
							!slice.isBlockEnd && slice.date.minute() % minimumSliceMins === 0
						)
						return {
							visibleTimeslices: blockVisibleSlices,
							sessions: blockSessions,
							gapSlice: group.gapSlice,
							gridStyle: this.buildPrintBlockGridStyle(group.slices, blockSessions, chunkRooms.length)
						}
					}).filter(b => b.sessions.length > 0 || b.gapSlice)
					chunks.push({
						key: `${dayKey || 'all'}-${rIdx}`,
						dayKey,
						dayLabel,
						rooms: chunkRooms,
						blocks
					})
				}
			}
			return chunks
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
			const scale = this.density === 'compact' ? 0.65 : this.density === 'comfortable' ? 1.4 : 1
			const minimumSliceMins = this.timeDensityMinutes || 30
			const baseSliceHeight = 60 * (minimumSliceMins / 30)
			let rows = ''
			rows += this.timeslices.map((slice, index) => {
				const next = this.timeslices[index + 1]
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
		getChunkSessionStyle (session, chunkRooms) {
			const roomIndex = chunkRooms.indexOf(session.room)
			const gridRow = `${getSliceName(session.start)} / ${getSliceName(session.end)}`
			if (roomIndex > -1) {
				return { 'grid-row': gridRow, 'grid-column': roomIndex + 2 }
			}
			return { 'grid-row': gridRow, 'grid-column': `2 / ${chunkRooms.length + 2}` }
		},
		buildPrintBlockGridStyle (blockSlices, blockSessions, totalRooms) {
			const sliceNames = new Set(blockSlices.map(s => s.name))
			const rowsList = blockSlices.map((slice, index) => {
				const next = blockSlices[index + 1]
				let height = 60
				if (slice.isBlockEnd || (index === blockSlices.length - 1 && !slice.hasSession && !slice.hasBreak && slice.hasEnd)) {
					height = 16
				} else if (slice.datebreak) {
					height = 36
				} else if (next) {
					height = Math.min(60, next.date.diff(slice.date, 'minutes') * 2)
				}
				return `[${slice.name}] minmax(${height}px, auto)`
			})
			const extraEndSlices = new Set()
			for (const session of blockSessions || []) {
				if (!session.end) continue
				const endName = getSliceName(session.end)
				if (!sliceNames.has(endName) && !extraEndSlices.has(endName)) {
					extraEndSlices.add(endName)
					rowsList.push(`[${endName}] 0px`)
				}
			}
			return {
				'--total-rooms': totalRooms,
				'grid-template-rows': rowsList.join(' ')
			}
		},
		getSessionStyle (session) {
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
			return {
				'grid-row': slice.name,
				'grid-column': '1 / -1',
			}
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
			.c-linear-schedule-session, .c-grid-schedule-break
				margin: 6px
				min-width: 0
				box-sizing: border-box
	.timeslice
		color: $clr-secondary-text-light
		padding: 8px 10px 0 16px
		white-space: nowrap
		position: sticky
		left: 0
		text-align: center
		background-color: $clr-grey-50
		border-top: 1px solid $clr-dividers-light
		z-index: 20
		&.datebreak
			font-weight: 700
			border-top: none
			border-bottom: none
			white-space: pre
			padding-top: 2px
			font-size: 12px
			line-height: 1.2
			overflow: hidden
			max-height: 100%
			align-content: start
		&.gap
			display: flex
			flex-direction: column
			align-items: center
			justify-content: flex-start
			padding: 4px 6px 0
			.timeslice-label
				line-height: 1.2
			.gap-dots
				display: flex
				flex-direction: column
				align-items: center
				gap: 4px
				margin-top: 5px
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
		left: 0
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
		padding: 4px 6px 0 10px
		font-size: 12px
		&.gap
			padding: 2px 4px 0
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
	.grid-viewport .grid
		.c-linear-schedule-session, .c-grid-schedule-break
			margin: 4px 3px
			min-height: 48px
			font-size: 12px
	.grid
		grid-template-columns: 60px repeat(var(--total-rooms), minmax(var(--room-col-min), 1fr)) auto
	.rooms-inner
		grid-template-columns: 60px repeat(var(--total-rooms), minmax(var(--room-col-min), 1fr)) auto

.c-grid-schedule.density-comfortable
	.timeslice
		padding: 12px 14px 0 20px
		font-size: 16px
		&.gap
			padding: 8px 8px 0
			.gap-dots
				gap: 5px
				margin-top: 6px
				.dot
					width: 4.5px
					height: 4.5px
					background-color: $clr-grey-700
	.rooms-bar .rooms-inner > .room
		font-size: 20px
		padding: 12px 6px
	.grid-viewport .grid
		.c-linear-schedule-session, .c-grid-schedule-break
			margin: 12px 9px
			min-height: 120px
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
		.sticky-header,
		.grid-viewport
			display: none
		.print-grids
			display: block
			.print-chunk
				&:not(:last-child)
					break-after: page
					page-break-after: always
				.print-day-header
					font-size: 16px
					font-weight: 700
					padding: 4px 0 8px
					border-bottom: 2px solid #999
					margin-bottom: 4px
					break-after: avoid
					page-break-after: avoid
				.print-rooms-bar
					display: grid
					grid-template-columns: 78px repeat(var(--total-rooms), 1fr)
					break-after: avoid
					page-break-after: avoid
					.room
						text-align: center
						font-size: 14px
						font-weight: 600
						padding: 6px 4px
						border-bottom: 2px solid #ccc
						min-width: 0
						.room-name
							display: block
							white-space: normal
							overflow-wrap: anywhere
				.print-grid
					display: grid
					grid-template-columns: 78px repeat(var(--total-rooms), 1fr)
					position: relative
					break-inside: avoid
					page-break-inside: avoid
					.timeslice
						padding: 4px 6px 0
						text-align: center
						break-inside: avoid
						page-break-inside: avoid
						-webkit-print-color-adjust: exact
						print-color-adjust: exact
						color-adjust: exact
					.timeline
						position: relative
						align-self: start
						left: 0
						-webkit-print-color-adjust: exact
						print-color-adjust: exact
						color-adjust: exact
						&.gap
							align-self: stretch
							z-index: 0
					.c-linear-schedule-session,
					.c-grid-schedule-break
						margin: 4px
						min-width: 0
						box-sizing: border-box
						break-inside: avoid
						page-break-inside: avoid
					.c-grid-schedule-break
						.time-box
							-webkit-print-color-adjust: exact
							print-color-adjust: exact
							color-adjust: exact
						.info
							-webkit-print-color-adjust: exact
							print-color-adjust: exact
							color-adjust: exact
				.print-gap-row
					display: grid
					grid-template-columns: 78px 1fr
					min-height: 36px
					position: relative
					break-inside: avoid
					page-break-inside: avoid
					.timeslice.gap
						padding: 4px 6px 0
						-webkit-print-color-adjust: exact
						print-color-adjust: exact
						color-adjust: exact
					.timeline.gap
						position: relative
						height: 100%
						left: 0
						-webkit-print-color-adjust: exact
						print-color-adjust: exact
						color-adjust: exact
</style>
