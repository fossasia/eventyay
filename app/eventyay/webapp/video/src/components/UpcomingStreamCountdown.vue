<template lang="pug">
.upcoming-stream-countdown(v-if="shouldShow")
	.content
		.label {{ $t('Up Next:') }}
		.title {{ upcomingStream.title || $t('Upcoming Stream') }}
		.separator |
		.countdown-label {{ $t('in') }}
		.countdown {{ formattedCountdown }}
		.time-label {{ $t('at') }}
		.time {{ formattedStartTime }}
</template>
<script>
import moment from 'lib/timetravelMoment'
import api from 'lib/api'
import { secondsUntilStart } from 'store/streamPolling'

export default {
	name: 'UpcomingStreamCountdown',
	props: {
		room: {
			type: Object,
			required: true
		}
	},
	data() {
		return {
			upcomingStream: null,
			timeUntilStart: 0,
			countdownInterval: null,
			fetching: false,
			fetchingRoomId: null,
			applyingStart: false,
			roomGeneration: 0,
			requestToken: 0,
			isUnmounted: false
		}
	},
	computed: {
		eventTimezone() {
			return this.$store.state.world?.timezone || 'UTC'
		},
		shouldShow() {
			return this.upcomingStream && this.timeUntilStart > 0
		},
		formattedCountdown() {
			if (this.timeUntilStart <= 0) return ''
			const duration = moment.duration(this.timeUntilStart, 'seconds')
			const hours = Math.floor(duration.asHours())
			const minutes = duration.minutes()
			const seconds = duration.seconds()
			if (hours > 0) {
				return `${hours}:${String(minutes).padStart(2, '0')}:${String(seconds).padStart(2, '0')}`
			}
			return `${minutes}:${String(seconds).padStart(2, '0')}`
		},
		formattedStartTime() {
			if (!this.upcomingStream?.start_time) return ''
			return moment(this.upcomingStream.start_time).tz(this.eventTimezone).format('h:mm A')
		}
	},
	watch: {
		room: {
			handler: 'onRoomChange',
			immediate: true
		},
		upcomingStream() {
			this.startCountdownTimer()
		},
		'room.upcomingStream'(stream) {
			if (this.isUnmounted) return
			if (stream === this.upcomingStream) return
			if (this.isStreamUpcoming(stream)) {
				this.upcomingStream = stream
				this.updateCountdown()
				return
			}
			this.upcomingStream = null
			this.timeUntilStart = 0
		}
	},
	created() {
		this.startCountdownTimer()
		if (typeof document !== 'undefined') {
			document.addEventListener('visibilitychange', this.onVisibilityChange)
		}
	},
	beforeUnmount() {
		this.isUnmounted = true
		this.roomGeneration += 1
		this.requestToken += 1
		this.fetching = false
		this.fetchingRoomId = null
		this.applyingStart = false
		if (this.countdownInterval) {
			clearInterval(this.countdownInterval)
			this.countdownInterval = null
		}
		if (typeof document !== 'undefined') {
			document.removeEventListener('visibilitychange', this.onVisibilityChange)
		}
	},
	methods: {
		getTickIntervalMs() {
			if (!this.upcomingStream) return 5000
			if (typeof document === 'undefined') return 250
			return document.visibilityState === 'visible' ? 250 : 5000
		},
		startCountdownTimer() {
			if (this.isUnmounted) return
			const intervalMs = this.getTickIntervalMs()
			if (this.countdownInterval) {
				clearInterval(this.countdownInterval)
				this.countdownInterval = null
			}
			this.countdownInterval = setInterval(() => {
				this.updateCountdown()
			}, intervalMs)
		},
		onVisibilityChange() {
			if (this.isUnmounted) return
			this.startCountdownTimer()
			this.updateCountdown()
		},
		isCurrentRoomGeneration(roomGeneration, roomId) {
			return (
				!this.isUnmounted &&
				this.roomGeneration === roomGeneration &&
				this.room?.id === roomId
			)
		},
		isCurrentRequest(requestToken, roomGeneration, roomId) {
			return (
				this.isCurrentRoomGeneration(roomGeneration, roomId) &&
				this.requestToken === requestToken
			)
		},
		onRoomChange(newRoom, oldRoom) {
			if (this.isUnmounted) return
			const nextRoomId = newRoom?.id ?? null
			const prevRoomId = oldRoom?.id ?? null
			if (nextRoomId !== prevRoomId || !oldRoom) {
				this.roomGeneration += 1
				this.requestToken += 1
				this.fetching = false
				this.fetchingRoomId = null
				this.applyingStart = false
				const initialStream = newRoom?.upcomingStream
				if (this.isStreamUpcoming(initialStream)) {
					this.upcomingStream = initialStream
					this.updateCountdown()
				} else {
					this.upcomingStream = null
					this.timeUntilStart = 0
				}
			}
			this.fetchNextStream()
		},
		isStreamUpcoming(stream) {
			if (!stream || !stream.start_time) return false
			return secondsUntilStart(stream.start_time, moment.now()) > 0
		},
		syncUpcoming(stream) {
			if (this.isUnmounted) return
			this.upcomingStream = stream
			if (!this.room?.id) return
			this.$store.commit('setRoomUpcomingStream', {
				roomId: this.room.id,
				stream,
				startsAt: stream?.start_time || null,
			})
			this.$store.dispatch('scheduleStreamBoundary', this.room.id)
		},
		clearStream() {
			if (this.isUnmounted) return
			this.syncUpcoming(null)
			this.timeUntilStart = 0
		},
		async fetchNextStream() {
			const roomId = this.room?.id
			if (!roomId || this.isUnmounted) return
			if (this.fetching && this.fetchingRoomId === roomId) return

			const requestToken = ++this.requestToken
			const roomGeneration = this.roomGeneration
			this.fetching = true
			this.fetchingRoomId = roomId
			try {
				const { organizer, event } = this.$store.getters.eventRouting
				if (!organizer || !event) {
					if (this.isCurrentRequest(requestToken, roomGeneration, roomId)) {
						this.clearStream()
					}
					return
				}

				const url = `/api/v1/organizers/${encodeURIComponent(organizer)}/events/${encodeURIComponent(event)}/rooms/${roomId}/streams/next`
				const authHeader = api._config.token
					? `Bearer ${api._config.token}`
					: api._config.clientId
						? `Client ${api._config.clientId}`
						: null
				const headers = { Accept: 'application/json' }
				if (authHeader) headers.Authorization = authHeader

				const response = await fetch(url, { headers, credentials: 'include', cache: 'no-store' })
				if (!this.isCurrentRequest(requestToken, roomGeneration, roomId)) return

				if (response.ok) {
					const stream = await response.json()
					if (!this.isCurrentRequest(requestToken, roomGeneration, roomId)) return
					if (this.isStreamUpcoming(stream)) {
						this.syncUpcoming(stream)
						this.updateCountdown()
					} else {
						this.clearStream()
					}
				} else {
					this.clearStream()
				}
			} catch (error) {
				if (!this.isCurrentRequest(requestToken, roomGeneration, roomId)) return
				console.warn('Failed to load the next scheduled stream', error)
				this.clearStream()
			} finally {
				if (this.requestToken === requestToken && !this.isUnmounted) {
					this.fetching = false
					this.fetchingRoomId = null
				}
			}
		},
		async updateCountdown() {
			if (this.isUnmounted || !this.upcomingStream) {
				if (!this.isUnmounted) {
					this.timeUntilStart = 0
				}
				return
			}
			const nowMs = moment.now()
			const remaining = secondsUntilStart(this.upcomingStream.start_time, nowMs)
			if (remaining == null) {
				this.timeUntilStart = 0
				return
			}
			this.timeUntilStart = remaining

			if (remaining === 0) {
				if (this.applyingStart) return
				const roomId = this.room?.id
				const roomGeneration = this.roomGeneration
				this.applyingStart = true
				const started = this.upcomingStream
				const endMs = started?.end_time ? Date.parse(started.end_time) : NaN
				const stillActive = !Number.isFinite(endMs) || endMs > nowMs
				this.upcomingStream = null
				this.timeUntilStart = 0
				try {
					if (started?.url && stillActive && roomId) {
						try {
							await this.$store.dispatch('fetchCurrentStream', roomId)
						} catch (error) {
							if (!this.isCurrentRoomGeneration(roomGeneration, roomId)) return
							console.warn('Failed to load the current scheduled stream', error)
						}
						if (!this.isCurrentRoomGeneration(roomGeneration, roomId)) return
						const room = this.$store.state.rooms?.find(item => item.id === roomId)
						if (!room?.currentStream?.url) {
							this.$store.commit('setRoomCurrentStream', { roomId, stream: started })
							this.$store.dispatch('scheduleStreamBoundary', roomId)
						}
					}
					if (!this.isCurrentRoomGeneration(roomGeneration, roomId)) return
					if (!this.upcomingStream || this.upcomingStream === started) {
						this.clearStream()
					}
					if (!this.fetching) {
						this.fetchNextStream()
					}
				} finally {
					if (this.isCurrentRoomGeneration(roomGeneration, roomId)) {
						this.applyingStart = false
					}
				}
			}
		}
	}
}
</script>
<style lang="stylus">
.upcoming-stream-countdown
	position: absolute
	bottom: 8px
	left: 8px
	z-index: 100
	background: linear-gradient(135deg, rgba(255, 255, 255, 0.98) 0%, rgba(250, 250, 255, 0.95) 100%)
	color: var(--clr-primary-text-dark)
	padding: 10px 16px
	border-radius: 6px
	border: 1px solid var(--clr-grey-300)
	box-shadow: 0 2px 8px rgba(0, 0, 0, 0.12), 0 0 0 1px rgba(255, 255, 255, 0.5)
	max-width: calc(100% - 16px)
	.content
		display: flex
		flex-direction: row
		align-items: center
		gap: 8px
		white-space: nowrap
		.label
			font-size: 13px
			font-weight: 700
			color: var(--clr-primary)
			text-transform: uppercase
		.title
			font-size: 14px
			font-weight: 600
			color: var(--clr-primary-text-dark)
			overflow: hidden
			text-overflow: ellipsis
			max-width: 200px
		.separator
			font-size: 13px
			color: var(--clr-grey-400)
		.countdown-label
			font-size: 13px
			color: var(--clr-secondary-text-dark)
		.countdown
			font-size: 16px
			font-weight: 700
			font-family: monospace
			color: var(--clr-primary)
		.time-label
			font-size: 13px
			color: var(--clr-secondary-text-dark)
		.time
			font-size: 14px
			font-weight: 600
			color: var(--clr-primary-text-dark)
</style>
