<template lang="pug">
.v-app(:key="`${userLocale}-${userTimezone}`", :class="{'has-background-room': backgroundRoom, 'override-sidebar-collapse': overrideSidebarCollapse}", :style="[browserhackStyle, mediaConstraintsStyle]")
	.fatal-connection-error(v-if="fatalConnectionError")
		template(v-if="fatalConnectionError.code === 'world.unknown_world'")
			.mdi.mdi-help-circle
			h1 {{ $t('Event not found') }}
		template(v-else-if="fatalConnectionError.code === 'connection.replaced'")
			.mdi.mdi-alert-octagon
			h1 {{ $t('You opened this event on a new device or tab.') }}
			bunt-button(@click="reload") {{ $t('Continue (disconnect other device)') }}
		template(v-else-if="['auth.denied', 'auth.invalid_token', 'auth.missing_token', 'auth.missing_id_or_token', 'auth.expired_token'].includes(fatalConnectionError.code)")
			.mdi.mdi-alert-octagon
			h1 {{ fatalAuthHeadline }}
				br
				small {{ fatalAuthText }}
			bunt-button(v-if="canRedirectToLogin", @click="redirectToLogin") {{ $t('Log in') }}
			bunt-button(v-else-if="!['auth.missing_token', 'auth.missing_id_or_token'].includes(fatalConnectionError.code)", @click="clearTokenAndReload") {{ fatalAuthAction }}
		template(v-else)
			h1 {{ $t('Connection refused') }}
		p.code {{ $t('error code:') }} {{ fatalConnectionError.code }}
	template(v-else-if="world")
		// AppBar stays fixed; only main content shifts
		app-bar(:show-actions="true", :show-user="true", @toggle-sidebar="toggleSidebar")
		transition(name="backdrop")
			.sidebar-backdrop(v-if="showMobileSidebar && $mq.below.m", @click="showMobileSidebar = false")
		.app-content(:class="{'sidebar-collapsed': sidebarCollapsed, 'is-admin-view': isAdminRoute}", role="main", tabindex="-1")
			// router-view no longer carries role=main; main landmark is the scroll container
			router-view(:key="$route.fullPath")
			//- defining keys like this keeps the playing dom element alive for uninterupted transitions
			//- Single MediaSource for room streaming (persists across navigation to prevent stream restart)
			media-source(v-if="streamingRoom && isUserGreeted && !hasFatalError(streamingRoom)", ref="mediaSource", :room="streamingRoom", :background="isStreamInBackground", :key="streamingRoom.id", :role="isStreamInBackground ? null : 'main'", @close="closeMediaSource", @leave="leaveMediaSource")
			media-source(v-if="call", ref="channelCallSource", :call="call", :background="call.channel !== $route.params.channelId", :key="call.id", @close="$store.dispatch('chat/leaveCall')")
			#media-source-iframes
			notifications(:hasBackgroundMedia="isStreamInBackground")
			transition(name="prompt")
				greeting-prompt(v-if="showProfileEditor", mode="edit", @close="closeProfileEditor")
				greeting-prompt(v-else-if="showGreetingPrompt", @close="dismissGreetingPrompt")
		organiser-sidebar(v-if="isAdminRoute", :collapsed="sidebarCollapsed", :show-mobile="showMobileSidebar", @close="showMobileSidebar = false")
		rooms-sidebar(v-else, :collapsed="sidebarCollapsed", :show-mobile="showMobileSidebar", @close="showMobileSidebar = false")
	.fatal-error(v-if="currentFatalError") {{ currentFatalError.message || currentFatalError.code }}
</template>
<script>
import { mapState } from 'vuex'
import { getLoginRedirectUrl } from 'store'
import { getFatalAuthDisplayCode, shouldRedirectToLogin } from 'store/loginRedirect'
import { computed, reactive } from 'vue'
import moment from 'lib/timetravelMoment'
import { inferRoomType, inferType } from 'lib/room-types'
import { loadStarredSharingPreference, updateStarredSharingPreference } from '@schedule/utils'
import AppBar from 'components/AppBar'
import RoomsSidebar from 'components/RoomsSidebar'
import OrganiserSidebar from 'components/OrganiserSidebar'
import MediaSource from 'components/MediaSource'
import Notifications from 'components/notifications'
import GreetingPrompt from 'components/profile/GreetingPrompt'
import { isRoomVisibleToAttendee } from 'lib/video-providers'
import { ACCOUNT_PUBLIC_PROFILE_PATH, platformUrl } from 'lib/urls'
import { getSidebarArea, loadSavedSidebarState, resolveSidebarCollapsed, toggleSidebarCollapsed } from 'lib/sidebarState'
import config from 'config'

const mediaModules = ['livestream.native', 'livestream.youtube', 'livestream.vimeo', 'call.bigbluebutton', 'call.janus', 'call.zoom', 'call.jitsi', 'call.loungemesh']
const stageToolModules = ['livestream.native', 'livestream.youtube', 'livestream.vimeo', 'call.janus']
const chatbarModules = ['chat.native', 'question', 'poll']

export default {
	components: { AppBar, RoomsSidebar, OrganiserSidebar, MediaSource, GreetingPrompt, Notifications },
	provide() {
		return {
			leaveMediaSource: (room) => this.leaveMediaSource(room),
			eventUrl: window.eventyay?.eventUrl || '',
			scheduleData: reactive({
				schedule: computed(() => this.$store.state.schedule?.schedule),
				sessions: computed(() => this.$store.getters['schedule/sessions']),
				rooms: computed(() => this.$store.getters['schedule/rooms']),
				days: computed(() => this.$store.getters['schedule/days']),
				favs: computed(() => this.$store.getters['schedule/favs'] || []),
				now: computed(() => this.$store.state.now),
				timezone: computed(() => this.$store.state.userTimezone || moment.tz.guess()),
				hasAmPm: new Intl.DateTimeFormat(undefined, {hour: 'numeric'}).resolvedOptions().hour12,
				scheduleLoaded: computed(() => this.$store.state.schedule?.scheduleLoaded),
				errorLoading: computed(() => this.$store.state.schedule?.errorLoading),
				speakersLookup: computed(() => this.$store.getters['schedule/speakersLookup']),
				sessionsBySpeaker: computed(() => this.$store.getters['schedule/sessionsBySpeaker']),
			}),
			scheduleFav: (id) => this.$store.dispatch('schedule/fav', id),
			scheduleUnfav: (id) => this.$store.dispatch('schedule/unfav', id),
			scheduleExporters: computed(() => this.$store.getters['schedule/exporters'] || []),
			scheduleMetaData: computed(() => this.$store.getters['schedule/scheduleMetaData'] || {}),
			linkTarget: '_blank',
			generateSessionLinkUrl: ({session}) => {
				if (session.url) return session.url
				return this.$router.resolve(this.getSessionRoute(session)).href
			},
			onSessionLinkClick: async (event, session) => {
				if (!session.url) {
					event.preventDefault()
					await this.$router.push(this.getSessionRoute(session))
				}
			},
			generateSpeakerLinkUrl: ({speaker} = {}) => {
				if (!speaker?.code) return ''
				return this.$router.resolve({name: 'schedule:speaker', params: {speakerId: speaker.code}}).href
			},
			onSpeakerLinkClick: async (event, speaker) => {
				event.preventDefault()
				if (!speaker?.code) return
				await this.$router.push({name: 'schedule:speaker', params: {speakerId: speaker.code}})
			},
			showJoinRoom: true,
			getJoinRoomLink: (session) => {
				if ((!session?.stream_url && !session?.has_video_room) || !session?.room) return ''
				const room = session.room
				const rawId = typeof room === 'object' ? (room.pretalx_id ?? room.id) : room
				const worldRoom = (this.rooms || []).find(r =>
					String(r.id) === String(typeof room === 'object' ? room.id : room) ||
					(r.pretalx_id != null && String(r.pretalx_id) === String(rawId))
				)
				if (!worldRoom?.id) return ''
				return this.$router.resolve({name: 'room', params: {roomId: worldRoom.id}}).href
			},
			generateStarrerLinkUrl: (user) => {
				if (!user?.url || !user?.code) return ''
				return this.$router.resolve({name: 'schedule:public-stars', params: {userCode: user.code}}).href
			},
			onStarrerLinkClick: async (event, user) => {
				if (user?.code && user?.url) {
					event.preventDefault()
					await this.$router.push({name: 'schedule:public-stars', params: {userCode: user.code}})
				}
			},
			scheduleUserLoggedIn: computed(() => !!this.$store.state.user),
			loadStarredSharingPreference: () => this.loadStarredSharingPreference(),
			updateStarredSharingPreference: (value) => this.updateStarredSharingPreference(value),
			onSaveTimezone: (timezone) => this.$store.dispatch('updateUserTimezone', timezone),
			translationMessages: window.eventyay?.translationMessages || {}
		}
	},
	data() {
		return {
			backgroundRoom: null,
			leftRoomId: null,
			previousRouteName: null,
			savedSidebarCollapsed: loadSavedSidebarState(),
			showMobileSidebar: false,
			windowHeight: null,
			shareStarredSessions: !!window.eventyay?.showPublicly,
			greetingDismissed: false,
		}
	},
	computed: {
		...mapState(['fatalConnectionError', 'fatalError', 'connected', 'socketCloseCode', 'world', 'rooms', 'user', 'mediaSourcePlaceholderRect', 'userLocale', 'userTimezone', 'roomFatalErrors']),
		...mapState('notifications', ['askingPermission']),
		...mapState('chat', ['call']),
		currentFatalError() {
			if (this.room && this.roomFatalErrors?.[this.room.id]) {
				return this.roomFatalErrors[this.room.id]
			}
			if (!this.room && this.$route?.name && this.roomFatalErrors) {
				const backgroundFatal = this.backgroundRoom && this.roomFatalErrors[this.backgroundRoom.id]
				if (backgroundFatal) return backgroundFatal
			}
			return this.fatalError?.roomId ? (this.room && this.fatalError.roomId === this.room.id ? this.fatalError : null) : this.fatalError
		},
		isPlatformAuthenticated() {
			return Boolean(window.eventyay?.isAuthenticated)
		},
		canRedirectToLogin() {
			return shouldRedirectToLogin({
				errorCode: this.fatalConnectionError?.code,
				isAuthenticated: this.isPlatformAuthenticated,
				loginRedirectUrl: getLoginRedirectUrl(),
			})
		},
		fatalAuthHeadline() {
			const code = getFatalAuthDisplayCode({
				errorCode: this.fatalConnectionError?.code,
				isAuthenticated: this.isPlatformAuthenticated,
			})
			return {
				'auth.denied': this.$t('Access denied'),
				'auth.invalid_token': this.$t('Your login is invalid'),
				'auth.missing_token': this.$t('You are not logged in'),
				'auth.missing_id_or_token': this.$t('You are not logged in'),
				'auth.expired_token': this.$t('Your login has expired'),
			}[code] || this.$t('Authentication failed')
		},
		fatalAuthText() {
			const code = getFatalAuthDisplayCode({
				errorCode: this.fatalConnectionError?.code,
				isAuthenticated: this.isPlatformAuthenticated,
			})
			return {
				'auth.denied': this.$t('You do not have permission to join this event.'),
				'auth.invalid_token': this.$t('Please log in again to continue.'),
				'auth.missing_token': this.$t('Log in to join this event.'),
				'auth.missing_id_or_token': this.$t('Log in to join this event.'),
				'auth.expired_token': this.$t('Please log in again to continue.'),
			}[code] || ''
		},
		fatalAuthAction() {
			return this.$t('Try again')
		},
		room() {
			const routeName = this.$route?.name
			if (!routeName) return
			const rooms = this.rooms || []
			if (routeName === 'about') {
				return rooms.find(room => room && room.modules && room.modules.some(m => m.type === 'page.landing'))
			}
			if (typeof routeName === 'string' && (routeName.startsWith('admin') || routeName === 'organizer')) {
				return null
			}
			const wantedId = this.$route.params?.roomId ? String(this.$route.params.roomId) : null
			if (wantedId) {
				return rooms.find(room => String(room.id) === wantedId || (room.pretalx_id != null && String(room.pretalx_id) === wantedId)) || null
			}
			return null
		},
		isAdminRoute() {
			const route = this.$route
			return Boolean(window.eventyay?.isOrganizerArea) ||
				this.isOrganizerRouteName(route?.name) ||
				route?.matched?.some(match => this.isOrganizerRouteName(match.name))
		},
		isOrganizerArea() {
			return Boolean(window.eventyay?.isOrganizerArea || this.isAdminRoute)
		},
		sidebarArea() {
			// The organizer area shares its sidebar state with Home, Tickets and Talks;
			// the attendee rooms list keeps its own.
			return getSidebarArea(this.isAdminRoute)
		},
		sidebarCollapsed() {
			return resolveSidebarCollapsed(this.sidebarArea, this.savedSidebarCollapsed[this.sidebarArea])
		},
		// TODO since this is used EVERYWHERE, use provide/inject?
		modules() {
			return this.room?.modules?.reduce((acc, module) => {
				acc[module.type] = module
				return acc
			}, {}) || {}
		},
		roomHasMedia() {
			if (this.hasFatalError(this.room)) return false
			if (this.room?.is_disabled || !isRoomVisibleToAttendee(this.room, this.world?.video_providers)) return false
			return this.room?.modules.some(module => mediaModules.includes(module.type))
		},
		// Single source of truth for which room should be streaming
		// Returns the current room if it has media, otherwise the background room
		streamingRoom() {
			if (this.roomHasMedia) return this.room
			if (this.isAdminRoute) return null
			if (this.backgroundRoom && !this.hasFatalError(this.backgroundRoom)) return this.backgroundRoom
			return null
		},
		// Determines if the streaming room should be shown in background (mini-window) mode
		// True when we have a background room that's different from the current room
		isStreamInBackground() {
			if (this.isAdminRoute) return false
			return this.backgroundRoom && this.room !== this.backgroundRoom
		},
		stageStreamCollapsed() {
			if (this.$mq.above.m) return false
			return this.mediaSourceRefs.media?.$refs.livestream ? !this.mediaSourceRefs.media.$refs.livestream.playing : false
		},
		// force open sidebar on medium screens on home page (with no media) so certain people can find the menu
		overrideSidebarCollapse() {
			return this.$mq.below.l &&
				this.$mq.above.m &&
				this.$route.name === 'about' &&
				!this.roomHasMedia
		},
		// safari cleverly includes the address bar cleverly in 100vh
		mediaConstraintsStyle() {
			const hasStageTools = this.room?.modules.some(module => stageToolModules.includes(module.type))
			const stateVal = this.$store.state.roomSidebarCollapsedByRoom?.[this.room?.id]
			const isSidebarCollapsed = stateVal !== undefined ? Boolean(stateVal) : true
			const hasChatbar = (
				(this.room?.modules.length > 1 && this.room?.modules.some(module => chatbarModules.includes(module.type))) ||
				(this.call && this.call.channel === this.$route.params.channelId)
			)
			const isMobileLayout = this.$mq?.below?.m
			const chatbarWidth = !hasChatbar || isMobileLayout
				? '0px'
				: (isSidebarCollapsed ? '44px' : '285px')
			const style = {
				'--chatbar-width': chatbarWidth,
				'--mobile-media-height': this.stageStreamCollapsed ? '56px' : 'min(56.25vw, 50vh)',
				'--has-stagetools': hasStageTools ? '1' : '0'
			}
			if (this.mediaSourcePlaceholderRect) {
				Object.assign(style, {
					'--mediasource-placeholder-top': this.mediaSourcePlaceholderRect.top + 'px',
					'--mediasource-placeholder-left': this.mediaSourcePlaceholderRect.left + 'px',
					'--mediasource-placeholder-height': this.mediaSourcePlaceholderRect.height + 'px',
					'--mediasource-placeholder-width': this.mediaSourcePlaceholderRect.width + 'px'
				})
			}
			return style
		},
		browserhackStyle() {
			return {
				'--vh100': this.windowHeight + 'px',
				'--vh': this.windowHeight && (this.windowHeight / 100) + 'px'
			}
		},
		// Map the named refs used for media sources into a single object so
		// other computed properties can safely reference them.
		mediaSourceRefs() {
			return {
				media: this.$refs.mediaSource,
				channel: this.$refs.channelCallSource
			}
		},
		isUserGreeted() {
			if (this.greetingDismissed) return true
			if (this.user?.profile?.greeted) return true
			if (this.isOrganizerArea || this.isAdminRoute || this.$store.getters.isAdminMode) return true
			if (this.user?.type === 'kiosk') return true
			const worldKey = this.world?.id || this.world?.slug
			const userKey = this.user?.id
			if (worldKey && userKey && typeof localStorage !== 'undefined') {
				try {
					if (localStorage.getItem(`eventyay_video_greeted_${worldKey}_${userKey}`)) {
						return true
					}
				} catch {}
			}
			return false
		},
		showGreetingPrompt() {
			if (!this.world || !this.user?.profile) return false
			if (this.isOrganizerArea || this.isAdminRoute || this.$store.getters.isAdminMode) return false
			if (this.user?.type === 'kiosk') return false
			if (this.$route?.name?.startsWith?.('standalone:')) return false
			return !this.isUserGreeted
		},
		showProfileEditor() {
			return Boolean(this.$store.state.profileEditorOpen && this.user?.profile && this.user.has_account === false)
		}
	},
	created() {
		this.previousRouteName = this.$route?.name ?? null
	},
	watch: {
		'$route': {
			handler(to, from) {
				this.previousRouteName = from?.name ?? null
				if (this.isOrganizerRouteName(to?.name) || to?.matched?.some(match => this.isOrganizerRouteName(match.name))) {
					this.backgroundRoom = null
				}
				if (!this.connected) {
					this.$store.dispatch('reconnect')
				}
				if (to?.params?.roomId && to.params.roomId !== from?.params?.roomId) {
					this.$store.commit('clearRoomFatalError', to.params.roomId)
				}
			},
			flush: 'sync'
		},
		'$store.state.profileEditorOpen': 'openAccountProfileIfLinked',
		'user.has_account': 'openAccountProfileIfLinked',
		world: 'worldChange',
		rooms: 'roomListChange',
		room: 'roomChange',
		call: 'callChange',
		roomFatalErrors: {
			handler() {
				if (this.backgroundRoom && this.hasFatalError(this.backgroundRoom)) {
					this.backgroundRoom = null
				}
			},
			deep: true
		},
		stageStreamCollapsed: {
			handler() {
				this.$store.commit('updateStageStreamCollapsed', this.stageStreamCollapsed)
			},
			immediate: true
		}
	},
	mounted() {
		this.windowHeight = window.innerHeight
		window.addEventListener('resize', this.onResize)
		window.addEventListener('focus', this.onFocus, true)
		window.addEventListener('pointerdown', this.onGlobalPointerDown, true)
		window.addEventListener('keydown', this.onKeydown, true)
	},
	beforeUnmount() {
		window.removeEventListener('resize', this.onResize)
		window.removeEventListener('focus', this.onFocus)
		window.removeEventListener('pointerdown', this.onGlobalPointerDown, true)
		window.removeEventListener('keydown', this.onKeydown, true)
	},
	methods: {
		closeProfileEditor() {
			this.$store.commit('setProfileEditorOpen', false)
		},
		// An old preferences link can be opened before the user is loaded; linked accounts edit on the account page.
		openAccountProfileIfLinked() {
			if (!this.$store.state.profileEditorOpen || !this.user?.has_account) return
			this.closeProfileEditor()
			window.location.assign(platformUrl(ACCOUNT_PUBLIC_PROFILE_PATH, config.basePath))
		},
		dismissGreetingPrompt() {
			this.greetingDismissed = true
			const worldKey = this.world?.id || this.world?.slug
			const userKey = this.user?.id
			if (worldKey && userKey && typeof localStorage !== 'undefined') {
				try {
					localStorage.setItem(`eventyay_video_greeted_${worldKey}_${userKey}`, 'true')
				} catch {}
			}
		},
		closeMediaSource() {
			this.backgroundRoom = null
		},
		leaveMediaSource(room) {
			const roomId = room?.id || this.streamingRoom?.id || this.room?.id
			this.leftRoomId = roomId ? String(roomId) : null
			this.backgroundRoom = null
			if (this.$route.params?.roomId || this.$route.name === 'room' || this.$route.name === 'room:manage') {
				const target = (this.isAdminRoute || window.eventyay?.isOrganizerArea)
					? { name: 'organizer' }
					: { name: 'about' }
				this.$router.push(target).catch(() => {
					this.$router.push('/').catch(() => {})
				})
			}
		},
		async loadStarredSharingPreference() {
			if (!this.$store.state.user) {
				this.shareStarredSessions = false
				return false
			}
			const eventUrl = window.eventyay?.eventUrl || ''
			const enabled = await loadStarredSharingPreference(eventUrl)
			this.shareStarredSessions = enabled
			return enabled
		},
		async updateStarredSharingPreference(value) {
			if (!this.$store.state.user) return false
			const eventUrl = window.eventyay?.eventUrl || ''
			const previous = this.shareStarredSessions
			this.shareStarredSessions = !!value
			try {
				const enabled = await updateStarredSharingPreference(eventUrl, this.shareStarredSessions)
				this.shareStarredSessions = enabled
				return enabled
			} catch {
				this.shareStarredSessions = previous
				throw new Error('sharing preference update failed')
			}
		},
		getSessionRoute(session) {
			if (session.room?.modules) {
				return {name: 'room', params: {roomId: session.room.id}}
			}
			return {name: 'schedule:talk', params: {talkId: session.id}}
		},
		hasFatalError(room) {
			return !!(room && this.roomFatalErrors?.[room.id])
		},
		onKeydown(e) {
			if ((e.key === 'Escape' || e.key === 'Esc') && this.showMobileSidebar) {
				this.showMobileSidebar = false
				// Prevent the Escape from triggering other handlers if we handled it
				e.stopPropagation()
			}
		},
		onResize() {
			// Only track height for CSS vars; no breakpoint-based sidebar behavior
			this.windowHeight = window.innerHeight
		},
		onFocus() {
			this.$store.dispatch('notifications/clearDesktopNotifications')
		},
		toggleSidebar() {
			if (this.$mq?.below?.m) {
				this.showMobileSidebar = !this.showMobileSidebar
			} else {
				toggleSidebarCollapsed(this.savedSidebarCollapsed, this.sidebarArea)
			}
		},
		onGlobalPointerDown(event) {
			if (!this.showMobileSidebar || this.$mq?.above?.m) return
			const sidebarEl = document.querySelector('.c-rooms-sidebar') || document.querySelector('.c-organiser-sidebar')
			const hamburgerEl = document.querySelector('.c-app-bar .navbar-toggle-sidebar')
			if (sidebarEl?.contains(event.target) || hamburgerEl?.contains(event.target)) return
			this.showMobileSidebar = false
		},
		redirectToLogin() {
			const url = getLoginRedirectUrl()
			if (url) {
				window.location.replace(url)
			}
		},
		clearTokenAndReload() {
			try {
				localStorage.removeItem('token')
				sessionStorage.removeItem('video_auth_mode')
			} catch (e) {}
			location.reload()
		},
		reload() {
			location.reload()
		},
		isOrganizerRouteName(name) {
			return typeof name === 'string' && (name.startsWith('admin') || name === 'organizer' || name === 'room:manage')
		},
		worldChange() {
			// initial connect
			document.title = this.world.title
		},
		callChange() {
			if (this.call) {
				// When a DM call starts, all other background media stops
				this.backgroundRoom = null
			}
		},
		roomChange(newRoom, oldRoom) {
			// HACK find out why this is triggered often
			if (newRoom === oldRoom) return
			// TODO non-room urls
			let title = this.world.title
			if (newRoom?.name) {
				title += ` | ${newRoom.name}`
			}
			document.title = title
			if (this.hasFatalError(newRoom)) {
				this.$store.dispatch('changeRoom', newRoom)
				this.backgroundRoom = null
				return
			}
			this.$store.dispatch('changeRoom', newRoom)
			const isExclusive = module => module.type === 'call.bigbluebutton' || module.type === 'call.zoom' || module.type === 'call.jitsi' || module.type === 'call.janus' || module.type === 'call.loungemesh'
			if (!this.$mq.above.m) return // no background rooms for mobile
			if (this.call) return // When a DM call is running, we never want background media
			if (this.isAdminRoute || this.isOrganizerRouteName(this.previousRouteName)) {
				this.backgroundRoom = null
				return
			}
			const newRoomHasMedia = newRoom && newRoom.modules && newRoom.modules.some(module => mediaModules.includes(module.type))
			// We treat "undefined / not callable" as true to avoid race conditions.
			let primaryWasPlaying = true
			const mediaRef = this.mediaSourceRefs.media
			if (typeof mediaRef?.isPlaying === 'function') {
				const result = mediaRef.isPlaying()
				if (result === false) primaryWasPlaying = false
			}
			if (oldRoom && this.leftRoomId && (String(oldRoom.id) === String(this.leftRoomId))) {
				this.leftRoomId = null
				this.backgroundRoom = null
				return
			}
			if (oldRoom &&
				this.rooms.includes(oldRoom) &&
				!this.backgroundRoom &&
				oldRoom.modules.some(module => mediaModules.includes(module.type)) &&
				!this.hasFatalError(oldRoom) &&
				primaryWasPlaying &&
				// don't background bbb room when switching to new bbb room
				!(newRoom?.modules.some(isExclusive) && oldRoom?.modules.some(isExclusive)) &&
				!newRoomHasMedia
			) {
				this.backgroundRoom = oldRoom
			} else if (newRoomHasMedia) {
				this.backgroundRoom = null
			}
			// returning to room currently playing in background should maximize again
			if (this.backgroundRoom && (
				newRoom === this.backgroundRoom ||
				// close background bbb room if entering new bbb room
				(newRoom?.modules.some(isExclusive) && this.backgroundRoom.modules.some(isExclusive))
			)) {
				this.backgroundRoom = null
			}
		},
		roomListChange() {
			if (this.room && !this.rooms.includes(this.room)) {
				this.$router.push('/').catch(() => {})
			}
			if (!this.backgroundRoom && !this.rooms.includes(this.backgroundRoom)) {
				this.backgroundRoom = null
			}
		}
	}
}
</script>
<style lang="stylus">
.v-app
	flex: auto
	min-height: 0
	display: flex
	flex-direction: column
	--sidebar-width: 250px
	--pretalx-clr-primary: var(--clr-primary)
	.app-content
		flex: 1 1 auto
		min-height: 0
		min-width: 0
		height: calc(100vh - 50px)
		display: flex
		flex-direction: column
		position: relative
		padding-top: 50px
		z-index: 1
		transition: padding-left 0.2s cubic-bezier(0.4, 0, 0.2, 1)
		&.is-admin-view
			container-type: inline-size
			container-name: admin-content
			background: #ffffff !important
		+above('m')
			padding-left: 250px !important
			&.sidebar-collapsed
				padding-left: 45px !important
		+below('m')
			padding-left: 0 !important
		> .c-schedule-view, > .c-speakers-list
			padding-left: 8px
			padding-right: 8px
		> .c-schedule-view, > .c-speaker-detail, > .c-speakers-list, > .c-talk-detail, > .c-public-stars
			flex: 1 1 auto
			min-height: 0
			min-width: 0
			width: 100%
			box-sizing: border-box
	.sidebar-backdrop
		position: fixed
		top: 50px
		left: 0
		right: 0
		bottom: 0
		background-color: rgba(0, 0, 0, 0.4)
		z-index: 110
		+above('m')
			display: none !important
		&.backdrop-enter-active, &.backdrop-leave-active
			transition: opacity .2s
		&.backdrop-enter-from, &.backdrop-leave-to
			opacity: 0
	.main-content
		grid-area: main
		display: flex
		flex-direction: column
		min-height: var(--vh100)
		min-width: 0
	.c-app-bar
		grid-area: app-bar
	.c-rooms-sidebar
		grid-area: rooms-sidebar
	.c-room-header
		grid-area: main
		height: 100vh
	> .bunt-progress-circular
		position: fixed
		top: 50%
		left: 50%
		transform: translate(-50%, -50%)
	.disconnected-warning
		position: fixed
		top: 64px
		left: 50%
		transform: translateX(-50%)
		display: flex
		align-items: center
		justify-content: space-between
		gap: 16px
		background: rgba(220, 38, 38, 0.95)
		backdrop-filter: blur(8px)
		color: #ffffff
		padding: 10px 18px
		box-sizing: border-box
		border-radius: 28px
		box-shadow: 0 8px 24px rgba(0, 0, 0, 0.25), 0 2px 6px rgba(0, 0, 0, 0.15)
		z-index: 2100
		max-width: 90vw
		.warning-content
			display: flex
			align-items: center
			gap: 10px
			.warning-icon
				font-size: 20px
			.warning-text
				display: flex
				flex-direction: column
				.title
					font-weight: 600
					font-size: 14px
					line-height: 1.2
				.subtitle
					font-size: 12px
					opacity: 0.9
					line-height: 1.2
		.warning-actions
			display: flex
			align-items: center
			gap: 8px
			.btn-retry
				button-style(color: #ffffff, style: clear)
				background: rgba(255, 255, 255, 0.2)
				border-radius: 16px
				padding: 4px 12px
				font-size: 12px
				font-weight: 600
				cursor: pointer
				transition: background 0.15s ease
				&:hover
					background: rgba(255, 255, 255, 0.35)
			.btn-dismiss
				background: none
				border: none
				color: #ffffff
				opacity: 0.8
				cursor: pointer
				display: flex
				align-items: center
				justify-content: center
				padding: 4px
				border-radius: 50%
				transition: opacity 0.15s ease, background 0.15s ease
				&:hover
					opacity: 1
					background: rgba(255, 255, 255, 0.2)
				.mdi
					font-size: 18px
	.fatal-error
		position: fixed
		top: 48px
		left: calc(50% - 240px)
		width: 480px
		background-color: $clr-danger
		color: $clr-primary-text-dark
		padding: 16px
		box-sizing: border-box
		text-align: center
		font-weight: 600
		font-size: 20px
		border-radius: 0 0 4px 4px
		z-index: 2000
	.connecting
		display: flex
		height: var(--vh100)
		width: 100vw
		flex-direction: column
		justify-content: center
		align-items: center
		&.is-organizer
			background: #ffffff
		.details
			text-align: center
			max-width: 400px
			margin-top: 30px
			color: var(--clr-text-secondary)
	.fatal-connection-error
		position: fixed
		top: 0
		left: 0
		right: 0
		bottom: 0
		display: flex
		flex-direction: column
		justify-content: center
		align-items: center
		.mdi
			font-size: 10vw
			color: $clr-danger
		h1
			font-size: 3vw
			text-align: center
		.code
			font-family: monospace
		.bunt-button
			themed-button-primary('large')
	.native-permission-blocker
		position: fixed
		top: 48px
		left: 0
		width: 100vw
		height: calc(var(--vh100) - 48px)
		z-index: 2000
		background-color: $clr-secondary-text-light
	#media-source-iframes
		position: absolute
		width: 0
		height: 0

html.schedule-is-fullscreen
	.c-app-bar,
	.c-rooms-sidebar,
	.c-organiser-sidebar,
	.sidebar-backdrop
		display: none

@media print
	@page
		size: A4 landscape
		margin: 5mm
	.v-app
		display: block !important
		overflow: visible !important
		height: auto !important
		.c-app-bar
			display: none !important
		.c-rooms-sidebar
			display: none !important
		.sidebar-backdrop
			display: none !important
		.disconnected-warning
			display: none !important
		.native-permission-blocker
			display: none !important
		.app-content
			padding-top: 0 !important
			height: auto !important
			overflow: visible !important
			display: block !important
		.pretalx-schedule
			height: auto !important
			overflow: visible !important
			&:fullscreen
				padding: 0
			.days
				position: static !important
			.error-messages
				display: none
		.pretalx-modal
			display: none !important
		.c-linear-schedule-session, .break
			break-inside: avoid
			page-break-inside: avoid
			box-shadow: none !important
			-webkit-print-color-adjust: exact
			print-color-adjust: exact
			color-adjust: exact
			.time-box
				-webkit-print-color-adjust: exact
				print-color-adjust: exact
				color-adjust: exact
			.info
				border: 1px solid #ccc !important
				border-left: none !important
				-webkit-print-color-adjust: exact
				print-color-adjust: exact
				color-adjust: exact
			.session-icons
				display: none
		.c-linear-schedule-session
			.info
				background: #fff !important
		.break
			.info
				-webkit-print-color-adjust: exact
				print-color-adjust: exact
				color-adjust: exact
		.c-grid-schedule
			overflow: visible !important
			.timeslice
				position: static !important
				-webkit-print-color-adjust: exact
				print-color-adjust: exact
				color-adjust: exact
				&.gap::before
					display: none
			.c-linear-schedule-session .time-box,
			.break .time-box
				-webkit-print-color-adjust: exact
				print-color-adjust: exact
				color-adjust: exact
		.powered-by
			display: none
</style>
