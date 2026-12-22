<template lang="pug">
.c-live-captions(:class="{'mode-docked': docked}", :style="{ '--caption-font-size': fontSizePx + 'px' }")
	.caption-log(ref="log")
		transition-group.caption-lines(name="caption-line", tag="div")
			.caption-line(v-for="line in lines", :key="line.id") {{ line.text }}
		.caption-placeholder(v-if="isReconnecting", role="status")
			span.listening-dot
			span {{ $t('Reconnecting captions...') }}
		.caption-placeholder(v-else-if="docked && lines.length === 0")
			span.listening-dot
			span {{ $t('Listening for live speech... Subtitles will stream here in real-time.') }}
</template>

<script>
import { applyCaption, createCaptionLines, dropLiveLine, reconnectDelay } from 'lib/caption-lines'
import { logOperational } from 'lib/operationalLog'

// One lost connection comes back in a second, so only tell about it when it takes longer.
const ATTEMPTS_BEFORE_NOTICE = 2

export default {
	name: 'LiveCaptions',
	props: {
		wsUrl: {
			type: String,
			default: null
		},
		textSize: {
			type: [Number, String],
			default: 13
		},
		docked: {
			type: Boolean,
			default: false
		}
	},
	data() {
		return {
			captions: createCaptionLines(),
			ws: null,
			reconnectAttempts: 0,
			reconnectTimeout: null
		}
	},
	computed: {
		lines() {
			return this.captions.lines
		},
		isReconnecting() {
			return this.reconnectAttempts >= ATTEMPTS_BEFORE_NOTICE
		},
		fontSizePx() {
			const presets = { auto: 13, small: 12, normal: 14, large: 16 }
			if (typeof this.textSize === 'string' && presets[this.textSize] != null) {
				return presets[this.textSize]
			}
			const n = Number(this.textSize)
			if (!Number.isFinite(n)) return 13
			return Math.min(18, Math.max(12, n))
		}
	},
	watch: {
		wsUrl(newUrl) {
			this.teardown()
			this.captions = createCaptionLines()
			this.reconnectAttempts = 0
			if (newUrl) {
				this.connect()
			}
		}
	},
	mounted() {
		window.addEventListener('online', this.reconnectNow)
		if (this.wsUrl) {
			this.connect()
		}
	},
	beforeUnmount() {
		window.removeEventListener('online', this.reconnectNow)
		this.teardown()
	},
	methods: {
		async connect() {
			this.clearReconnectTimer()
			if (!this.wsUrl) return

			this.ws = new WebSocket(this.wsUrl)
			this.ws.onmessage = this.onMessage
			this.ws.onclose = () => {
				this.ws = null
				this.captions = dropLiveLine(this.captions)
				// Skip reconnect after teardown / language switch (wsUrl cleared).
				if (this.wsUrl) {
					this.attemptReconnect()
				}
			}
			this.ws.onerror = () => {
				logOperational({action: 'captions.ws', outcome: 'failure', backend: 'captions', error_code: 'ws_error'})
				this.ws?.close()
			}
		},
		async teardown() {
			this.clearReconnectTimer()
			if (this.ws) {
				const ws = this.ws
				this.ws = null
				ws.onclose = null
				ws.onerror = null
				ws.onmessage = null
				ws.close()
			}
		},
		clearReconnectTimer() {
			if (this.reconnectTimeout) {
				clearTimeout(this.reconnectTimeout)
				this.reconnectTimeout = null
			}
		},
		attemptReconnect() {
			this.reconnectTimeout = setTimeout(() => {
				this.connect()
			}, reconnectDelay(this.reconnectAttempts))
			this.reconnectAttempts++
		},
		reconnectNow() {
			if (this.wsUrl && !this.ws) this.connect()
		},
		async onMessage(event) {
			try {
				if (event.data instanceof Blob) {
					return
				}

				const data = JSON.parse(event.data)
				// VoxBento accepts the socket before it checks access, so only a message shows that it works.
				this.reconnectAttempts = 0
				if (data.type !== 'caption' && data.type !== 'translated_caption') {
					return
				}
				this.captions = applyCaption(this.captions, data, this.docked ? 24 : 2)
				this.$nextTick(() => {
					if (this.$refs.log) {
						this.$refs.log.scrollTop = this.$refs.log.scrollHeight
					}
				})
			} catch (e) {
				console.error('Failed to parse caption message', e)
			}
		}
	}
}
</script>

<style lang="stylus">
.c-live-captions
	position: absolute
	bottom: 20px
	left: 50%
	transform: translateX(-50%)
	width: calc(100% - 32px)
	max-width: 800px
	pointer-events: none
	z-index: 40
	display: flex
	flex-direction: column
	align-items: center
	text-align: center
	box-sizing: border-box

	.caption-log
		max-height: calc(3em + 12px)
		overflow-y: hidden
		text-align: center
		width: 100%

	.caption-line
		color: #ffffff
		font-weight: 600
		font-size: var(--caption-font-size, 13px)
		line-height: 1.35
		background: rgba(0, 0, 0, 0.82)
		padding: 4px 12px
		border-radius: 4px
		box-shadow: 0 2px 8px rgba(0, 0, 0, 0.6)
		display: inline-block
		margin-bottom: 4px
		max-width: 100%
		overflow-wrap: anywhere
		text-shadow: 0 1px 2px rgba(0, 0, 0, 0.8)
		letter-spacing: 0.2px

	.caption-line-enter-active
		transition: opacity 0.22s ease, transform 0.22s ease
	.caption-line-enter-from
		opacity: 0
		transform: translateY(6px)
	@media (prefers-reduced-motion: reduce)
		.caption-line-enter-active
			transition: none

	&.mode-docked
		position: relative
		bottom: auto
		left: auto
		transform: none
		width: 100%
		max-width: 100%
		height: 100%
		min-height: 0
		pointer-events: auto
		z-index: auto
		align-items: stretch
		text-align: left

		.caption-log
			flex: 1
			min-height: 0
			max-height: 100%
			overflow-y: auto
			text-align: left
			width: 100%
			padding: 0
			display: flex
			flex-direction: column
			gap: 2px

		.caption-lines
			display: flex
			flex-direction: column
			gap: 2px

		.caption-line-move
			transition: transform 0.2s ease
		@media (prefers-reduced-motion: reduce)
			.caption-line-move
				transition: none

		.caption-line
			display: block
			box-shadow: none
			text-shadow: none
			color: var(--clr-text-primary, #1e293b)
			font-weight: 500
			font-size: var(--caption-font-size, 13px)
			line-height: 1.25
			padding: 2px 8px
			border-radius: 4px
			background-color: var(--clr-grey-50, #f8f9fa)
			border-left: 3px solid var(--clr-primary, #2185d0)
			margin-bottom: 0

		.caption-placeholder
			display: flex
			align-items: center
			gap: 8px
			padding: 4px 8px
			color: var(--clr-text-secondary, #64748b)
			font-size: 13px
			font-style: italic
			line-height: 1.25

			.listening-dot
				width: 8px
				height: 8px
				border-radius: 50%
				background-color: var(--clr-primary, #2185d0)
				animation: pulse-dot 1.5s infinite
				flex: none
			@media (prefers-reduced-motion: reduce)
				.listening-dot
					animation: none

@keyframes pulse-dot
	0%
		opacity: 0.3
		transform: scale(0.8)
	50%
		opacity: 1
		transform: scale(1.3)
	100%
		opacity: 0.3
		transform: scale(0.8)
</style>
