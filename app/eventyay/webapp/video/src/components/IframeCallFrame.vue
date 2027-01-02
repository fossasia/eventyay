<template lang="pug">
.c-iframe-call-frame(:class="[`size-${size}`, `provider-${providerName}`]")
	call-connection-state(v-if="error", mode="error", :detail="errorMsg || ''", :size="size", @retry="connect")
	call-connection-state(v-else-if="!embedReady", mode="connecting", :size="size")
	profile-rejoin-notice(v-if="!error", v-show="embedReady", :key="joinKey", @rejoin="connect")
	.iframe-viewport(v-if="joinUrl && !error", :class="{ 'is-connecting': !embedReady }")
		iframe.call-iframe(
			ref="iframeEl",
			:key="joinKey",
			:src="joinUrl",
			allow="camera *; microphone *; fullscreen *; display-capture *; autoplay *; clipboard-write *; clipboard-read *",
			allowfullscreen="true",
			allowusermedia="true",
			@load="onIframeLoaded",
			@error="onIframeError"
		)
</template>

<script>
import api from 'lib/api'
import { logOperational } from 'lib/operationalLog'
import {
	canInspectIframeDocument,
	isIframeShowingBrowserError,
	probeEmbedOriginReachable,
} from 'lib/iframeEmbed'
import CallConnectionState from 'components/CallConnectionState'
import ProfileRejoinNotice from 'components/ProfileRejoinNotice'

const EMBED_READY_TIMEOUT_MS = 45000

export default {
	name: 'IframeCallFrame',
	components: { CallConnectionState, ProfileRejoinNotice },
	props: {
		room: {
			type: Object,
			required: true
		},
		module: {
			type: Object,
			required: true
		},
		provider: {
			type: String,
			default: ''
		},
		size: {
			type: String,
			default: 'normal'
		}
	},
	emits: ['connected', 'hangup', 'error'],
	data() {
		return {
			joinUrl: null,
			joinKey: 0,
			embedReady: false,
			embedPreflightOk: false,
			error: null,
			errorMsg: null,
			embedReadyTimeout: null,
		}
	},
	computed: {
		providerName() {
			if (this.provider) return this.provider
			if (this.module?.type === 'call.zoom') return 'zoom'
			if (this.module?.type === 'call.loungemesh') return 'loungemesh'
			return 'call'
		}
	},
	async created() {
		await this.connect()
	},
	mounted() {
		this.messageHandler = (event) => {
			if (!this.$refs.iframeEl || event.source !== this.$refs.iframeEl.contentWindow) return
			if (this.joinUrl) {
				try {
					const expectedOrigin = new URL(this.joinUrl, window.location.href).origin
					if (expectedOrigin !== 'null' && event.origin !== expectedOrigin) return
				} catch (e) {}
			}
			const data = event.data || {}
			if (
				data.type === 'hangup' ||
				data === 'hangup' ||
				data.event === 'loungemesh:leave' ||
				data.action === 'loungemesh:leave' ||
				(data.source === 'loungemesh' && (data.action === 'leave' || data.type === 'hangup' || data.type === 'leave'))
			) {
				this.$emit('hangup')
			}
			if (
				data.source === 'loungemesh' &&
				(data.type === 'ready' || data.event === 'loungemesh:ready' || data.action === 'ready')
			) {
				this.finishEmbedReady()
			}
		}
		window.addEventListener('message', this.messageHandler)
	},
	beforeUnmount() {
		this.clearEmbedReadyTimeout()
		if (this.messageHandler) {
			window.removeEventListener('message', this.messageHandler)
		}
		this.cleanupMedia()
	},
	methods: {
		clearEmbedReadyTimeout() {
			if (this.embedReadyTimeout) {
				clearTimeout(this.embedReadyTimeout)
				this.embedReadyTimeout = null
			}
		},
		scheduleEmbedReadyTimeout() {
			this.clearEmbedReadyTimeout()
			this.embedReadyTimeout = setTimeout(() => {
				if (!this.embedReady && this.joinUrl && !this.error) {
					this.onIframeError()
				}
			}, EMBED_READY_TIMEOUT_MS)
		},
		finishEmbedReady() {
			if (this.embedReady || this.error) return
			this.clearEmbedReadyTimeout()
			this.embedReady = true
			this.$emit('connected')
			logOperational({ action: 'iframe.load', outcome: 'success', backend: this.providerName })
		},
		async connect() {
			this.embedReady = false
			this.embedPreflightOk = false
			this.error = null
			this.errorMsg = null
			this.joinUrl = null
			this.joinKey++
			this.clearEmbedReadyTimeout()
			const provider = this.providerName
			const rpcMethod = `${provider}.room_url`
			try {
				const response = await api.call(rpcMethod, { room: this.room.id })
				if (!response?.url) {
					throw new Error('No join URL returned')
				}
				const reachable = await probeEmbedOriginReachable(response.url)
				if (!reachable) {
					throw new Error(this.$t('Meeting server is currently unavailable.'))
				}
				this.embedPreflightOk = true
				this.joinUrl = response.url
				this.scheduleEmbedReadyTimeout()
				logOperational({ action: `${provider}.join`, outcome: 'success', backend: provider })
			} catch (err) {
				this.embedReady = false
				this.error = err
				this.errorMsg = err?.apiError?.message || this.$t('Meeting server is currently unavailable.')
				logOperational({
					action: `${provider}.join`,
					outcome: 'failure',
					backend: provider,
					error_code: err?.code || 'join_failed'
				})
				this.$emit('error', err)
			}
		},
		onIframeLoaded() {
			const iframe = this.$refs.iframeEl
			if (!iframe || this.error || this.embedReady) return
			if (!this.embedPreflightOk) {
				this.onIframeError()
				return
			}
			if (isIframeShowingBrowserError(iframe)) {
				this.onIframeError()
				return
			}
			if (!canInspectIframeDocument(iframe)) {
				// Cross-origin: preflight already verified the origin is reachable.
				this.finishEmbedReady()
				return
			}
			this.finishEmbedReady()
		},
		onIframeError() {
			this.clearEmbedReadyTimeout()
			this.embedReady = false
			this.error = true
			this.errorMsg = this.errorMsg || this.$t('Meeting server is currently unavailable.')
			logOperational({ action: 'iframe.error', outcome: 'failure', backend: this.providerName, error_code: 'iframe_error' })
			this.$emit('error', new Error('iframe_error'))
		},
		cleanupMedia() {
			this.clearEmbedReadyTimeout()
			if (this.$refs.iframeEl) {
				try {
					this.$refs.iframeEl.src = 'about:blank'
				} catch (e) {}
			}
			this.joinUrl = null
			this.embedReady = false
		},
		hangup() {
			this.cleanupMedia()
			this.$emit('hangup')
		}
	}
}
</script>

<style lang="stylus">
.c-iframe-call-frame
	flex: auto
	height: 100%
	width: 100%
	display: flex
	flex-direction: column
	position: relative
	overflow: hidden
	background-color: #111827

	.iframe-viewport
		flex: auto
		width: 100%
		height: 100%
		position: relative
		overflow: hidden

		&.is-connecting
			visibility: hidden
			position: absolute
			inset: 0
			pointer-events: none

		.call-iframe
			border: none
			width: 100%
			height: 100%
			display: block


</style>