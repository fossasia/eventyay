<template lang="pug">
.c-bbb-call-frame(:class="[`size-${size}`]")
	call-connection-state(v-if="loading && !error", mode="connecting", :size="size")
	call-connection-state(v-else-if="error", mode="error", :detail="errorMsg || ''", :size="size", @retry="joinBBB")
	profile-rejoin-notice(v-if="joinUrl && !error", @rejoin="rejoin")
	.bbb-viewport(v-show="!error && joinUrl")
		iframe.bbb-iframe(
			ref="iframeEl",
			:src="joinUrl",
			allow="camera *; microphone *; fullscreen *; display-capture *; autoplay *",
			allowfullscreen="true",
			allowusermedia="true",
			@load="onIframeLoaded"
			@error="onIframeError"
		)
</template>

<script>
import api from 'lib/api'
import {logOperational} from 'lib/operationalLog'
import { isIframeShowingBrowserError } from 'lib/iframeEmbed'
import CallConnectionState from 'components/CallConnectionState'
import ProfileRejoinNotice from 'components/ProfileRejoinNotice'

export default {
	name: 'BBBCallFrame',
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
		size: {
			type: String,
			default: 'normal'
		}
	},
	emits: ['connected', 'hangup', 'error'],
	data() {
		return {
			joinUrl: null,
			loading: true,
			error: null,
			errorMsg: null,
		}
	},
	async created() {
		await this.joinBBB()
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
			if (event.data?.type === 'hangup' || event.data === 'hangup') {
				this.$emit('hangup')
			}
		}
		window.addEventListener('message', this.messageHandler)
	},
	beforeUnmount() {
		if (this.messageHandler) {
			window.removeEventListener('message', this.messageHandler)
		}
		this.cleanupMedia()
	},
	methods: {
		async joinBBB() {
			this.loading = true
			this.error = null
			this.errorMsg = null
			try {
				const response = await api.call('bbb.room_url', { room: this.room.id })
				if (response?.url) {
					this.joinUrl = response.url
					logOperational({action: 'bbb.join', outcome: 'success', backend: 'bbb'})
				} else {
					throw new Error('No join URL returned')
				}
			} catch (err) {
				this.loading = false
				this.error = err
				logOperational({action: 'bbb.join', outcome: 'failure', backend: 'bbb', error_code: err?.code === 'bbb.join.missing_profile' ? 'missing_profile' : 'join_failed'})
				if (err?.code === 'bbb.join.missing_profile') {
					this.errorMsg = this.$t('Please update your display name in your profile to join.')
				} else {
					this.errorMsg = this.$t('Meeting server is currently unavailable.')
				}
				this.$emit('error', err)
			}
		},
		onIframeLoaded() {
			if (this.error) return
			if (isIframeShowingBrowserError(this.$refs.iframeEl)) {
				this.onIframeError()
				return
			}
			this.loading = false
			this.$emit('connected')
			logOperational({action: 'iframe.load', outcome: 'success', backend: 'bbb'})
		},
		onIframeError() {
			this.loading = false
			this.error = true
			this.errorMsg = this.$t('Meeting server is currently unavailable.')
			logOperational({action: 'iframe.error', outcome: 'failure', backend: 'bbb', error_code: 'iframe_error'})
			this.$emit('error', new Error('iframe_error'))
		},
		cleanupMedia() {
			if (this.$refs.iframeEl) {
				try {
					this.$refs.iframeEl.src = 'about:blank'
				} catch (e) {}
			}
			this.joinUrl = null
		},
		hangup() {
			this.cleanupMedia()
			this.$emit('hangup')
		},
		async rejoin() {
			this.cleanupMedia()
			await this.joinBBB()
		}
	}
}
</script>

<style lang="stylus">
.c-bbb-call-frame
	flex: auto
	height: 100%
	width: 100%
	display: flex
	flex-direction: column
	position: relative
	overflow: hidden
	background-color: #111827

	.bbb-viewport
		flex: auto
		width: 100%
		height: 100%
		position: relative
		overflow: hidden

		.bbb-iframe
			border: none
			width: 100%
			height: 100%
			display: block


</style>
