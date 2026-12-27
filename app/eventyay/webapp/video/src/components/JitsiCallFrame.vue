<template lang="pug">
.c-jitsi-call-frame(:class="[`size-${size}`]")
	call-connection-state(v-if="loading && !error", mode="connecting", :size="size")
	call-connection-state(v-else-if="error", mode="error", :detail="errorMsg || ''", :size="size", @retry="joinJitsi")
	profile-rejoin-notice(v-if="directMode && !error", v-show="!loading", :key="joinKey", @rejoin="joinJitsi")
	.jitsi-container(ref="jitsiContainer", v-show="!error")
</template>

<script>
import api from 'lib/api'
import {logOperational} from 'lib/operationalLog'
import CallConnectionState from 'components/CallConnectionState'
import ProfileRejoinNotice from 'components/ProfileRejoinNotice'

export default {
	name: 'JitsiCallFrame',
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
	emits: ['connected', 'hangup', 'error', 'participants-change'],
	data() {
		return {
			loading: true,
			error: null,
			errorMsg: null,
			jitsiApi: null,
			isDestroyed: false,
			conferenceJoined: false,
			userHungUp: false,
			hasEmittedConnected: false,
			normalLeave: false,
			admitted: false,
			directMode: false,
			joinKey: 0
		}
	},
	computed: {
		publicPreview() {
			return this.$store.state.user?.public_preview || null
		}
	},
	watch: {
		// Keep the in-call name and photo in step with a profile or visibility change made elsewhere.
		publicPreview(preview) {
			if (!preview || !this.jitsiApi || !this.conferenceJoined) return
			this.applyPublicPreview(preview)
		}
	},
	async mounted() {
		await this.joinJitsi()
	},
	beforeUnmount() {
		this.isDestroyed = true
		this.cleanupMedia()
		this.releaseRoomSlot()
	},
	methods: {
		applyPublicPreview(preview) {
			if (!preview || !this.jitsiApi) return
			try {
				if (preview.display_name) this.jitsiApi.executeCommand('displayName', String(preview.display_name))
				this.jitsiApi.executeCommand('avatarUrl', preview.avatar?.url || '')
			} catch (error) {
				console.warn('Could not update the Jitsi display name', error)
			}
		},
		async joinJitsi() {
			this.loading = true
			this.error = null
			this.errorMsg = null
			this.conferenceJoined = false
			this.userHungUp = false
			this.hasEmittedConnected = false
			this.normalLeave = false
			this.directMode = false
			this.joinKey++
			this.cleanupMedia()
			await this.$nextTick()

			try {
				const config = await api.call('jitsi.room_config', { room: this.room.id })
				this.admitted = true
				if (this.isDestroyed) {
					this.releaseRoomSlot()
					return
				}

				const isHttp = (config.protocol && config.protocol.startsWith('http:')) || (config.url && config.url.startsWith('http:'))
				if (typeof window !== 'undefined' && window.location && window.location.protocol === 'https:' && isHttp) {
					throw new Error('Jitsi server must use HTTPS when Eventyay is served over HTTPS')
				}
				const scheme = isHttp ? 'http' : 'https'
				const wsScheme = isHttp ? 'ws' : 'wss'
				const serverUrl = config.url || `${scheme}://${config.domain}`

				// Clean Eventyay meeting defaults
				const defaultToolbarButtons = [
					'camera', 'microphone', 'desktop', 'chat', 'raisehand',
					'participants-pane', 'tileview', 'select-background',
					'settings', 'fullscreen', 'videoquality', 'hangup'
				]
				const configOverwrite = {
					p2p: { enabled: false },
					enableLayerSuspension: true,
					resolution: 720,
					prejoinPageEnabled: false,
					prejoinConfig: { enabled: false },
					enableLobby: false,
					lobby: { enable: false },
					tokenAuthUrl: null,
					securityUi: { hideLobbyButton: true, disablePassword: true },
					requireDisplayName: false,
					disableDeepLinking: true,
					enableWelcomePage: false,
					welcomePage: { disabled: true },
					disableThirdPartyRequests: true,
					disableInviteFunctions: true,
					disablePolls: true,
					whiteboard: { enabled: false },
					toolbarConfig: { alwaysVisible: false, timeout: 4000 },
					toolbarButtons: config.configOverwrite?.toolbarButtons || defaultToolbarButtons,
					hideConferenceTimer: false,
					...(config.domain && !config.domain.includes('meet.jit.si') ? {
						bosh: `${scheme}://${config.domain}/http-bind`,
						websocket: `${wsScheme}://${config.domain}/xmpp-websocket`
					} : {}),
					...(config.configOverwrite || {})
				}

				if (!config.moderator) {
					configOverwrite.fileRecordingsEnabled = false
					configOverwrite.liveStreamingEnabled = false
					configOverwrite.disableRemoteMute = true
					configOverwrite.disableModeratorIndicator = true
					configOverwrite.securityUi = { hideLobbyButton: true, disablePassword: true }
					configOverwrite.remoteVideoMenu = { disableKick: true, disableGrantModerator: true, disablePrivateChat: false }
					configOverwrite.participantsPane = { hideModeratorSettingsTab: true, hideMoreActionsButton: true, hideMuteAllButton: true }
					configOverwrite.breakoutRooms = { hideAddRoomButton: true, hideAutoAssignButton: true, hideJoinRoomButton: true, hideModeratorSettingsTab: true, hideMoreActionsButton: true, hideMuteAllButton: true }
				}

				const interfaceConfigOverwrite = {
					APP_NAME: 'Eventyay Video',
					NATIVE_APP_NAME: 'Eventyay Video',
					PROVIDER_NAME: 'Eventyay',
					SHOW_JITSI_WATERMARK: false,
					SHOW_BRAND_WATERMARK: false,
					SHOW_POWERED_BY: false,
					SHOW_WATERMARK_FOR_GUESTS: false,
					SHOW_CHROME_EXTENSION_BANNER: false,
					SHOW_PROMOTIONAL_CLOSE_PAGE: false,
					HIDE_DEEP_LINKING_LOGO: true,
					GENERATE_ROOMNAMES_ON_WELCOME_PAGE: false,
					RECENT_LIST_ENABLED: false,
					TOOLBAR_ALWAYS_VISIBLE: false,
					DISABLE_VIDEO_BACKGROUND: true,
					DISABLE_JOIN_LEAVE_NOTIFICATIONS: false,
					...(config.interfaceConfigOverwrite || {})
				}

				await this.$nextTick()
				if (this.isDestroyed) return
				if (!this.$refs.jitsiContainer) {
					throw new Error('Jitsi container not available')
				}

				const safeUserInfo = {}
				if (config.userInfo?.displayName) {
					safeUserInfo.displayName = String(config.userInfo.displayName).trim()
				}
				if (config.userInfo?.email) {
					safeUserInfo.email = String(config.userInfo.email).trim()
				}
				if (config.userInfo?.avatar && typeof config.userInfo.avatar === 'string' && config.userInfo.avatar.trim() && !config.userInfo.avatar.includes('[object')) {
					safeUserInfo.avatarURL = config.userInfo.avatar.trim()
				}

				const jitsiOptions = {
					roomName: config.roomName,
					parentNode: this.$refs.jitsiContainer,
					serverURL: serverUrl,
					protocol: scheme,
					scheme: scheme,
					noSSL: (scheme === 'http'),
					configOverwrite,
					interfaceConfigOverwrite,
					userInfo: safeUserInfo
				}
				if (config.jwt) {
					jitsiOptions.jwt = config.jwt
				}

				// This Jitsi external_api build ignores serverURL and noSSL and always
				// iframes https://<domain>. An HTTP server such as localhost:8002 then
				// receives a TLS handshake and the meeting never loads.
				if (scheme === 'http') {
					this.directMode = true
					this.mountDirectConference(this.directConferenceUrl(
						serverUrl,
						config.roomName,
						config.jwt,
						configOverwrite,
						interfaceConfigOverwrite,
						safeUserInfo
					))
					return
				}

				const JitsiMeetExternalAPI = await this.loadJitsiExternalApi(config)
				if (this.isDestroyed) return
				this.jitsiApi = new JitsiMeetExternalAPI(config.domain, jitsiOptions)

				// Ensure iframe permissions are fully set
				this.$nextTick(() => {
					const iframe = this.$refs.jitsiContainer?.querySelector('iframe')
					if (iframe) {
						iframe.setAttribute('allow', 'camera *; microphone *; display-capture *; autoplay *; clipboard-write *; screen-wake-lock *; speaker-selection *')
						iframe.setAttribute('allowfullscreen', 'true')
						iframe.setAttribute('allowusermedia', 'true')
					}
				})

				// Once the iframe is mounted, reveal it immediately so the user can interact
				setTimeout(() => {
					if (!this.isDestroyed) {
						this.loading = false
					}
				}, 400)

				this.jitsiApi.addListener('videoConferenceJoined', () => {
					this.loading = false
					this.conferenceJoined = true
					logOperational({action: 'jitsi.join', outcome: 'success', backend: 'jitsi'})
					if (!this.hasEmittedConnected) {
						this.hasEmittedConnected = true
						this.$emit('connected')
					}
					if (config.roomDisplayName) {
						try {
							this.jitsiApi.executeCommand('subject', config.roomDisplayName)
						} catch (e) {}
					}
					if (!config.jwt && safeUserInfo.displayName) {
						try {
							this.jitsiApi.executeCommand('displayName', safeUserInfo.displayName)
						} catch (e) {}
					}
					if (!config.jwt && safeUserInfo.email) {
						try {
							this.jitsiApi.executeCommand('email', safeUserInfo.email)
						} catch (e) {}
					}
					if (this.publicPreview) {
						this.applyPublicPreview(this.publicPreview)
					} else if (safeUserInfo.avatarURL) {
						try {
							this.jitsiApi.executeCommand('avatarUrl', safeUserInfo.avatarURL)
						} catch (e) {}
					}
					try {
						this.jitsiApi.executeCommand('setTileView', true)
					} catch (e) {}
				})

				this.jitsiApi.addListener('videoConferenceLeft', () => {
					this.conferenceJoined = false
					this.normalLeave = true
					this.releaseRoomSlot()
				})

				this.jitsiApi.addListener('readyToClose', () => {
					this.normalLeave = true
					this.hangup()
				})

				this.jitsiApi.addListener('participantJoined', (p) => {
					this.$emit('participants-change', p)
				})

				this.jitsiApi.addListener('participantLeft', (p) => {
					this.$emit('participants-change', p)
				})
			} catch (err) {
				this.loading = false
				this.error = err
				this.releaseRoomSlot()
				const serverCode = err?.apiError?.code || err?.code
				const errorCode = serverCode === 'jitsi.join.missing_profile'
					? 'missing_profile'
					: (serverCode === 'jitsi.server_unavailable'
						? 'server_unavailable'
						: (serverCode === 'jitsi.concurrent_rooms_exceeded' ? 'concurrent_rooms_exceeded' : 'join_failed'))
				logOperational({action: 'jitsi.join', outcome: 'failure', backend: 'jitsi', error_code: errorCode})
				if (serverCode === 'jitsi.join.missing_profile') {
					this.errorMsg = this.$t('Please update your display name in your profile to join.')
				} else if (serverCode === 'jitsi.server_unavailable') {
					this.errorMsg = this.$t('No active meeting server available.')
				} else if (serverCode === 'jitsi.concurrent_rooms_exceeded') {
					this.errorMsg = this.$t('All video rooms included in the organizer\'s plan are in use, including rooms in its other events. Please try again when another room has ended.')
				} else {
					this.errorMsg = this.$t('Meeting server is currently unavailable.')
				}
				this.$emit('error', err)
			}
		},
		directConferenceUrl(serverUrl, roomName, jwt, configOverwrite, interfaceConfigOverwrite, userInfo) {
			const base = `${String(serverUrl).replace(/\/+$/, '')}/${encodeURIComponent(roomName)}`
			const query = new URLSearchParams()
			if (jwt) query.set('jwt', jwt)
			const hash = []
			const append = (prefix, value) => {
				if (Array.isArray(value)) {
					hash.push(`${prefix}=${encodeURIComponent(JSON.stringify(value))}`)
					return
				}
				if (value && typeof value === 'object') {
					Object.entries(value).forEach(([key, nested]) => append(`${prefix}.${key}`, nested))
					return
				}
				if (value === undefined || value === null || value === '') return
				// Jitsi parses each hash value as JSON and drops the key when that fails.
				const encoded = typeof value === 'string' ? JSON.stringify(value) : String(value)
				hash.push(`${prefix}=${encodeURIComponent(encoded)}`)
			}
			append('config', configOverwrite)
			append('interfaceConfig', interfaceConfigOverwrite)
			append('userInfo', userInfo)
			const search = query.toString()
			return `${base}${search ? `?${search}` : ''}${hash.length ? `#${hash.join('&')}` : ''}`
		},
		mountDirectConference(src) {
			const iframe = document.createElement('iframe')
			iframe.className = 'jitsi-direct-frame'
			iframe.setAttribute('allow', 'camera *; microphone *; display-capture *; autoplay *; clipboard-write *; screen-wake-lock *; speaker-selection *')
			iframe.setAttribute('allowfullscreen', 'true')
			iframe.setAttribute('allowusermedia', 'true')
			iframe.addEventListener('load', () => {
				if (this.isDestroyed) return
				this.loading = false
				this.conferenceJoined = true
				logOperational({action: 'jitsi.join', outcome: 'success', backend: 'jitsi'})
				if (!this.hasEmittedConnected) {
					this.hasEmittedConnected = true
					this.$emit('connected')
				}
			})
			iframe.src = src
			this.$refs.jitsiContainer.appendChild(iframe)
		},
		toggleMic() {
			if (!this.jitsiApi) return false
			this.jitsiApi.executeCommand('toggleAudio')
			return true
		},
		toggleCamera() {
			if (!this.jitsiApi) return false
			this.jitsiApi.executeCommand('toggleVideo')
			return true
		},
		cleanupMedia() {
			if (this.jitsiApi) {
				try {
					this.jitsiApi.dispose()
				} catch (e) {}
				this.jitsiApi = null
			}
			if (this.$refs.jitsiContainer) {
				this.$refs.jitsiContainer.innerHTML = ''
			}
		},
		releaseRoomSlot() {
			if (!this.admitted) return
			this.admitted = false
			api.call('jitsi.leave', { room: this.room.id }).catch(() => {
				logOperational({action: 'jitsi.leave', outcome: 'failure', backend: 'jitsi', error_code: 'leave_failed'})
			})
		},
		hangup() {
			this.userHungUp = true
			if (this.jitsiApi) {
				try {
					this.jitsiApi.executeCommand('hangup')
				} catch (e) {}
			}
			this.cleanupMedia()
			this.$emit('hangup')
		},
		async loadJitsiExternalApi(config) {
			const baseUrl = config.url || (String(config.protocol).startsWith('http:') ? `http://${config.domain}` : `https://${config.domain}`)
			if (typeof window !== 'undefined' && window.location && window.location.protocol === 'https:' && baseUrl.startsWith('http:')) {
				throw new Error('Jitsi server must use HTTPS when Eventyay is served over HTTPS')
			}
			if (window.JitsiMeetExternalAPI) {
				return window.JitsiMeetExternalAPI
			}
			const scriptUrl = `${baseUrl.replace(/\/+$/, '')}/external_api.js`

			return new Promise((resolve, reject) => {
				const script = document.createElement('script')
				script.src = scriptUrl
				script.async = true
				script.onload = () => {
					if (window.JitsiMeetExternalAPI) {
						resolve(window.JitsiMeetExternalAPI)
					} else {
						reject(new Error('JitsiMeetExternalAPI missing on window'))
					}
				}
				script.onerror = () => reject(new Error(`Failed to load script: ${scriptUrl}`))
				document.head.appendChild(script)
			})
		}
	}
}
</script>

<style lang="stylus">
.c-jitsi-call-frame
	flex: auto
	height: 100%
	width: 100%
	display: flex
	flex-direction: column
	position: relative
	overflow: hidden
	background-color: #111827

	.jitsi-container
		flex: auto
		width: 100%
		height: 100%
		position: relative

		iframe
			border: none
			width: 100%
			height: 100%
			display: block


</style>
