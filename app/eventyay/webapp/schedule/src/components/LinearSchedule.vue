<template lang="pug">
.c-linear-schedule(v-scrollbar.y="", :class="'density-' + density")
	.bucket(v-for="({date, sessions, isPending}, index) of sessionBuckets")
		.bucket-label(:ref="isPending ? 'pending' : getBucketName(date)", :data-date="isPending ? null : date.toISOString()")
			.day(v-if="showDayHeaders && (isPending || index === 0 || date.clone().startOf('day').diff(sessionBuckets[index - 1].date.clone().startOf('day'), 'days') > 0)") {{ isPending ? pendingHeaderLabel : date.clone().tz(timezone).format('dddd, D MMMM') }}
			template(v-for="session of sessions")
				component(
					:is="SessionComponent",
					v-if="isProperSession(session)",
					:session="session",
					:now="now",
					:timezone="timezone",
					:locale="locale",
					:hasAmPm="hasAmPm",
					:showFavCount="showFavCount",
					:faved="session.id && favSet.has(session.id)",
					:onHomeServer="onHomeServer",
					:showDate="showsMultiDay",
					@fav="$emit('fav', session.id)",
					@unfav="$emit('unfav', session.id)"
				)
				.break(v-else-if="showBreaks")
					.title {{ getLocalizedString(session.title) }}
</template>
<script>
import moment from 'moment-timezone'
import { getLocalizedString, normalizePopularityCount, isDocumentScroller, runWithoutSmoothScroll, bindPassiveScroll, shouldAutoScrollSchedule } from '../utils'
import TalkSession from './Session'
import ShiftSession from '../teamshifts-adapter/Session.vue'
import { isShiftSchedule } from '../teamshifts-adapter'

export default {
	components: { TalkSession, ShiftSession },
	inject: {
		scheduleData: { default: null },
	},
	props: {
		sessions: Array,
		rooms: Array,
		locale: String,
		hasAmPm: Boolean,
		timezone: String,
		showFavCount: {
			type: Boolean,
			default: false
		},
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
		scrollParent: Element,
		onHomeServer: Boolean,
		disableAutoScroll: Boolean,
		sortBy: {
			type: String,
			default: 'title',
			validator: v => ['title', 'title_desc', 'popularity'].includes(v)
		},
		includeRoomSortKey: {
			type: Boolean,
			default: false
		},
		includeDateSortKey: {
			type: Boolean,
			default: false
		},
		includePopularitySortKey: {
			type: Boolean,
			default: false
		},
		showBreaks: {
			type: Boolean,
			default: true
		},
		density: {
			type: String,
			default: 'default'
		}
	},
	data () {
		return {
			getLocalizedString,
			scrolledDay: null,
			_scrollDayUpdate: false
		}
	},
	computed: {
		SessionComponent () {
			const data = this.scheduleData?.value ?? this.scheduleData
			return isShiftSchedule(data) ? ShiftSession : TalkSession
		},
		popularitySortEnabled () {
			return this.includePopularitySortKey || this.sortBy === 'popularity'
		},
		favSet () {
			return new Set(this.favs || [])
		},
		showsMultiDay () {
			return !this.includeDateSortKey
		},
		pendingHeaderLabel () {
			const m = (typeof window !== 'undefined' && window.PRETALX_MESSAGES) || {}
			return m.schedule_pending_secondary || this.$t('To be announced')
		},
		/** First session bucket per calendar day (for toolbar day jump without scanning all buckets). */
		bucketFirstByDay () {
			const map = Object.create(null)
			for (const b of this.sessionBuckets) {
				if (!b.date) continue
				const k = b.date.format('YYYY-MM-DD')
				if (map[k] === undefined) map[k] = b
			}
			return map
		},
		showDayHeaders () {
			return this.includeDateSortKey
		},
		sessionBuckets () {
			if (!this.includeDateSortKey) {
				const sortedFlat = this.sortBucketSessions(this.sessions)
				const firstStart = sortedFlat.find(session => session.start)?.start
				const fallbackDate = firstStart ? firstStart.clone().startOf('day') : moment()
				return [{
					date: fallbackDate,
					sessions: sortedFlat
				}]
			}

			const buckets = {}
			const seenBreakIds = {}
			const pendingSessions = []
			for (const session of this.sessions) {
				if (!session.start) {
					if (session.id) pendingSessions.push(session)
					continue
				}
				const key = this.getBucketName(session.start)
				if (!buckets[key]) {
					buckets[key] = []
					seenBreakIds[key] = new Set()
				}
				if (!session.id) {
					// Remove duplicate breaks (same start, end and text) using a Set for O(1) lookup.
					const breakId = `${session.start}${session.end}${session.title}`
					session.break_id = breakId
					if (!seenBreakIds[key].has(breakId)) {
						seenBreakIds[key].add(breakId)
						buckets[key].push(session)
					}
				} else {
					buckets[key].push(session)
				}
			}
			const needsTitleSort = ['title', 'title_desc'].includes(this.sortBy) && !this.includeDateSortKey
			const groupedBuckets = Object.entries(buckets).map(([date, sessions]) => {
				const sortedSessions = this.sortBucketSessions(sessions)
				const bucket = {
					date: sessions[0].start,
					sessions: sortedSessions
				}
				if (needsTitleSort) {
					let repr = null
					for (const s of sortedSessions) {
						if (this.isProperSession(s)) { repr = s; break }
					}
					bucket._sortKey = repr || sortedSessions[0]
				}
				return bucket
			})

			if (needsTitleSort) {
				return groupedBuckets.sort((a, b) => {
					const bySort = this.sessionComparator(a._sortKey, b._sortKey)
					if (bySort !== 0) return bySort
					return a.date.diff(b.date)
				})
			}
			if (pendingSessions.length) {
				const sortedPending = this.sortBucketSessions(pendingSessions)
				groupedBuckets.push({
					date: null,
					isPending: true,
					sessions: sortedPending,
				})
			}
			return groupedBuckets
		},
		sortObserverKey () {
			return [this.sortBy, this.includeRoomSortKey, this.includeDateSortKey, this.includePopularitySortKey].join('|')
		}
	},
	watch: {
		forceScrollDay () {
			if (this.pendingGoToNow) {
				return
			}
			this.scrollToDay(this.currentDay, { force: true })
		},
		async sortObserverKey () {
			await this.$nextTick()
			this.publishScrolledDay()
		},
		scrollParent () {
			this.rebindDayTracking()
		},
		currentDay (day) {
			if (this._scrollDayUpdate) {
				this._scrollDayUpdate = false
				return
			}
			if (this.pendingGoToNow) {
				return
			}
			this.scrollToDay(day)
		}
	},
	async mounted () {
		const fragment = (window.location.hash || '').slice(1)
		const autoScroll = shouldAutoScrollSchedule({
			disableAutoScroll: this.disableAutoScroll,
			fragment,
			currentDay: this.currentDay,
			now: this.now,
			timezone: this.timezone
		}) || this.pendingGoToNow
		await this.$nextTick()
		this.rebindDayTracking()
		if (!autoScroll) return
		await new Promise(resolve => requestAnimationFrame(resolve))
		this.scrollToNow({ smooth: false })
	},
	beforeUnmount () {
		this.unbindDayTracking()
	},
	methods: {
		titleSortKey (session) {
			const localizedTitle = getLocalizedString(session?.title)
			return (localizedTitle || '').toString().toLowerCase()
		},
		roomSortKey (session) {
			const localizedRoom = getLocalizedString(session?.room?.name)
			return (localizedRoom || '').toString().toLowerCase()
		},
		trackSortKey (session) {
			const localizedTrack = getLocalizedString(session?.track?.name)
			return (localizedTrack || '').toString().toLowerCase()
		},
		sessionComparator (a, b) {
			if (!a?.id && b?.id) return 1
			if (a?.id && !b?.id) return -1
			if (!a?.id && !b?.id) return 0

			if (this.popularitySortEnabled) {
				const popularityA = normalizePopularityCount(a)
				const popularityB = normalizePopularityCount(b)
				const popCmp = popularityB - popularityA
				if (popCmp !== 0) return popCmp
			}

			if (this.includeRoomSortKey) {
				const roomCmp = this.roomSortKey(a).localeCompare(this.roomSortKey(b))
				if (roomCmp !== 0) return roomCmp
			}

			if (this.includeDateSortKey) {
				if (a.schedule_pending && !b.schedule_pending) return 1
				if (!a.schedule_pending && b.schedule_pending) return -1
				if (a.schedule_pending || b.schedule_pending || !a.start || !b.start) {
					const direction = this.sortBy === 'title_desc' ? -1 : 1
					return this.titleSortKey(a).localeCompare(this.titleSortKey(b)) * direction
				}
				const dateCmp = a.start.diff(b.start)
				if (dateCmp !== 0) return dateCmp
				const roomCmp = this.roomSortKey(a).localeCompare(this.roomSortKey(b))
				if (roomCmp !== 0) return roomCmp
				const trackCmp = this.trackSortKey(a).localeCompare(this.trackSortKey(b))
				if (trackCmp !== 0) return trackCmp
			}

			const direction = this.sortBy === 'title_desc' ? -1 : 1
			const titleCmp = this.titleSortKey(a).localeCompare(this.titleSortKey(b))
			if (titleCmp !== 0) return titleCmp * direction

			return 0
		},
		sortBucketSessions (sessions) {
			return [...sessions].sort((a, b) => this.sessionComparator(a, b))
		},
		isProperSession (session) {
			// breaks and such don't have ids
			return !!session.id
		},
		getBucketName (date) {
			return `bucket-${date.format('YYYY-MM-DD-HH-mm')}`
		},
		getOffsetTop () {
			const rect = this.$parent.$el.getBoundingClientRect()
			return rect.top + window.scrollY
		},
		getStickyClearance () {
			const root = this.$el.closest('.pretalx-schedule') || this.$el.closest('.c-schedule-view')
			let offset = 40
			if (root) {
				const parsed = parseFloat(getComputedStyle(root).getPropertyValue('--pretalx-sticky-top-offset'))
				if (Number.isFinite(parsed)) offset = parsed
			}
			let toolbarHeight = 0
			const toolbar = root?.querySelector('.c-schedule-toolbar')
			if (toolbar) toolbarHeight = toolbar.getBoundingClientRect().height
			let versionWarning = 0
			if (root) {
				const vh = parseFloat(getComputedStyle(root).getPropertyValue('--pretalx-version-warning-height'))
				versionWarning = Number.isFinite(vh) ? vh : 0
			}
			return Math.max(0, offset) + toolbarHeight + versionWarning + 6
		},
		scrollToNow({ smooth = false } = {}) {
			if (!this.includeDateSortKey || !this.sessionBuckets?.length) return
			// Pending accepted sessions have no start time and must not become the scroll target.
			const datedBuckets = this.sessionBuckets.filter(bucket => bucket.date)
			if (!datedBuckets.length) return
			const nowIndex = datedBuckets.findIndex(bucket => this.now < bucket.date)
			const nowBucket = nowIndex < 0
				? datedBuckets[datedBuckets.length - 1]
				: datedBuckets[Math.max(0, nowIndex - 1)]
			if (!nowBucket?.date) return
			const el = this.$refs[this.getBucketName(nowBucket.date)]?.[0]
			if (!el) return
			const clearance = this.getStickyClearance()
			const rect = el.getBoundingClientRect()
			const scrollEl = this.scrollParent
			const isWindowScroll = isDocumentScroller(scrollEl)
			const delta = isWindowScroll
				? rect.top - clearance
				: rect.top - scrollEl.getBoundingClientRect().top - clearance
			if (Math.abs(delta) < 2) return
			runWithoutSmoothScroll(scrollEl, () => {
				if (!isWindowScroll) {
					scrollEl.scrollTop += delta
				} else {
					window.scrollBy({ top: delta })
				}
			})
		},
		rebindDayTracking () {
			this.unbindDayTracking()
			this._unbindDayScroll = bindPassiveScroll(this.scrollParent, () => this.publishScrolledDay())
			this.publishScrolledDay()
		},
		unbindDayTracking () {
			this._unbindDayScroll?.()
			this._unbindDayScroll = null
		},
		publishScrolledDay () {
			if (!this.showDayHeaders) return
			const labels = this.$el?.querySelectorAll('.bucket-label[data-date]')
			if (!labels?.length) return
			const origin = isDocumentScroller(this.scrollParent) ? 0 : this.scrollParent.getBoundingClientRect().top
			const line = origin + this.getStickyClearance()
			let day = moment(labels[0].dataset.date).tz(this.timezone).startOf('day')
			for (const el of labels) {
				if (el.getBoundingClientRect().top > line + 2) break
				const next = moment(el.dataset.date).tz(this.timezone).startOf('day')
				if (!day || next.format('YYYY-MM-DD') !== day.format('YYYY-MM-DD')) day = next
			}
			const dayStr = day.format('YYYY-MM-DD')
			if (!dayStr || dayStr === this.currentDay) return
			this.scrolledDay = day
			this._scrollDayUpdate = true
			this.$emit('changeDay', day)
		},
		scrollToDay (day, { force = false } = {}) {
			if (!this.showDayHeaders || !day) return
			const dayStr = day.format ? day.format('YYYY-MM-DD') : day
			if (!force && this.scrolledDay?.format('YYYY-MM-DD') === dayStr) return
			const dayBucket = this.bucketFirstByDay[dayStr]
			if (!dayBucket) return
			const el = this.$refs[this.getBucketName(dayBucket.date)]?.[0]
			if (!el) return
			runWithoutSmoothScroll(this.scrollParent, () => {
				if (this.scrollParent) {
					const top = el.getBoundingClientRect().top - this.scrollParent.getBoundingClientRect().top + this.scrollParent.scrollTop - 8
					this.scrollParent.scrollTop = top
				} else {
					window.scrollTo(0, el.offsetTop + this.getOffsetTop() - 8)
				}
			})
			this.scrolledDay = moment.tz(dayStr, 'YYYY-MM-DD', this.timezone).startOf('day')
		}
	}
}
</script>
<style lang="stylus">
.c-linear-schedule
	display: flex
	flex-direction: column
	min-height: 0
	.bucket
		padding-top: 8px
		.bucket-label
			font-size: 14px
			font-weight: 500
			color: $clr-secondary-text-light
			padding-left: 0
			.day
				font-weight: 600
		.break
			z-index: 10
			margin: 4px 0
			padding: 8px 10px
			border-radius: 6px
			border: border-separator()
			border-left: 4px solid $clr-grey-500
			background-color: $clr-white
			display: flex
			justify-content: center
			align-items: center
			.title
				font-size: 14px
				font-weight: 500
				color: $clr-secondary-text-light

@media (max-width: 600px)
	.c-linear-schedule
		.bucket
			padding-top: 6px
			.bucket-label
				font-size: 13px
				padding-left: 2px
			.break
				margin: 4px 0
				padding: 6px 10px
				.title
					font-size: 13px

.c-linear-schedule.density-compact
	.bucket
		padding-top: 4px
		.bucket-label
			font-size: 12px
		.break
			margin: 4px 4px
			padding: 4px
			.title
				font-size: 16px

.c-linear-schedule.density-comfortable
	.bucket
		padding-top: 14px
		.bucket-label
			font-size: 16px
		.break
			margin: 12px 8px
			padding: 12px
			.title
				font-size: 22px
</style>
