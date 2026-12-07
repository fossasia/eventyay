<template lang="pug">
.c-room-header
	.ui-page-header(v-if="!modules['page.markdown'] && !modules['page.landing'] && $route.name !== 'room:manage'")
		bunt-icon-button.btn-back(@click="onBack", :aria-label="$t('Back to Overview')") arrow-left
		.room-info
			.room-name(v-if="room && room.name", v-html="$emojify(room.name)")
			.room-session(v-if="currentSession") {{ $localize(currentSession.title) }}
		//- bunt-icon-button(v-if="$features.enabled('schedule-control')", @click="showEditSchedule = true") calendar_edit
		.actions
			bunt-icon-button(v-if="modules['call.bigbluebutton'] && hasPermission('room:bbb.recordings')", :aria-label="$t('Recordings')", @click="showRecordingsPrompt = true") file-video-outline
	.content-pending(v-if="roomId && !room && $store.state.showConnectionLost")
		connection-lost-prompt
	router-view(v-else-if="!roomId || room", :room="room", :modules="modules")
	transition(name="prompt")
		recordings-prompt(v-if="showRecordingsPrompt && room", :room="room", @close="showRecordingsPrompt = false")
</template>
<script>
// TODO
// better ellipsing for room name + session title on small screens
import {mapGetters, mapState} from 'vuex'
import { inferRoomType, inferType } from 'lib/room-types'
import { hasOrganizerTraits } from 'lib/traitGrants'
import { isRoomVisibleToAttendee } from 'lib/video-providers'
import RecordingsPrompt from 'components/RecordingsPrompt'
import ConnectionLostPrompt from 'components/ConnectionLostPrompt'

const PERMISSIONS_TO_MANAGE = [
	'room:chat.moderate',
	'room:question.moderate',
	'room:poll.manage'
]

export default {
	components: { RecordingsPrompt, ConnectionLostPrompt },
	inject: {
		leaveMediaSource: { default: null }
	},
	props: {
		roomId: String
	},
	data() {
		return {
			showRecordingsPrompt: false,
			_redirectCheckTimer: null
		}
	},
	computed: {
		...mapGetters(['hasPermission']),
		...mapState(['rooms']),
		...mapGetters('schedule', ['sessions', 'currentSessionPerRoom']),
		room() {
			if (this.roomId === undefined) {
				const rooms = this.rooms || []
				const infoRoom = rooms.find(room => room && room.modules && room.modules.some(m => m.type === 'page.landing'))
				if (infoRoom) return infoRoom

				return {
					name: 'About',
					modules: [{
						type: 'page.landing'
					}]
				}
			}
			const wantedId = String(this.roomId)
			return this.rooms?.find(room => String(room.id) === wantedId || (room.pretalx_id != null && String(room.pretalx_id) === wantedId))
		},
		roomType() {
			if (!this.room) return null
			const type = Array.isArray(this.room.module_config)
				? inferType({ module_config: this.room.module_config })
				: inferRoomType(this.room)
			return type ? type.id : null
		},
		modules() {
			if (!this.room || !this.room.modules) return {}
			return this.room.modules.reduce((acc, module) => {
				acc[module.type] = module
				return acc
			}, {})
		},
		currentSession() {
			if (!this.$features.enabled('schedule-control') || !this.room) return
			return this.currentSessionPerRoom?.[this.room.id]?.session
		},
		canManage() {
			for (const permission of PERMISSIONS_TO_MANAGE) {
				if (this.hasPermission(permission)) return true
			}
			return false
		},
		hasOrganiserPermissions() {
			if (!window.eventyay?.isOrganizerArea) return false
			if (window.eventyay?.hasOrganiserPermissions) return true
			const tokenTraits = this.$store.state.user?.traits || []
			return (
				hasOrganizerTraits(tokenTraits) ||
				this.hasPermission('world:users.list') ||
				this.hasPermission('world:update') ||
				this.hasPermission('room:update')
			)
		},
		isVideoCallRoom() {
			return Boolean(
				this.modules['call.bigbluebutton'] ||
				this.modules['call.jitsi'] ||
				this.modules['call.janus'] ||
				this.modules['call.zoom'] ||
				this.modules['call.loungemesh']
			)
		}
	},
	watch: {
		room: {
			handler: 'scheduleRedirectIfUninitiated',
			deep: true
		},
		rooms: 'scheduleRedirectIfUninitiated',
		roomId: 'scheduleRedirectIfUninitiated'
	},
	methods: {
		scheduleRedirectIfUninitiated() {
			if (this._redirectCheckTimer) {
				clearTimeout(this._redirectCheckTimer)
			}
			this._redirectCheckTimer = setTimeout(() => {
				this._redirectCheckTimer = null
				this.redirectIfUninitiated()
			}, 50)
		},
		redirectIfUninitiated() {
			// Only enforce this for direct room navigation (/rooms/:roomId).
			// Home ('/') will always show the first available room.
			if (this.roomId === undefined) return
			// Wait until rooms have loaded.
			if (!this.rooms) return
			// If user is attendee, prevent direct URL access to disabled rooms
			if (!this.hasOrganiserPermissions) {
				if (!this.room || this.room.is_disabled || !isRoomVisibleToAttendee(this.room, this.$store.state.world?.video_providers)) {
					if (this.$route.name === 'about') return
					this.$router.replace({name: 'about'})
					return
				}
			}
			// If the room does not exist or is unconfigured, redirect to home.
			const inferred = this.room
				? (Array.isArray(this.room.module_config)
					? inferType({ module_config: this.room.module_config })
					: inferRoomType(this.room))
				: null
			if (!inferred) {
				if (this.$route.name === 'about') return
				this.$router.replace({name: 'about'})
			}
		},
		async onBack() {
			if (this.leaveMediaSource) {
				this.leaveMediaSource(this.room)
			} else {
				if (window.eventyay?.isOrganizerArea || this.$route.name === 'organizer' || this.$route.name?.startsWith('admin')) {
					this.$router.push({ name: 'organizer' }).catch(() => {})
				} else {
					this.$router.push({ name: 'about' }).catch(() => {
						this.$router.push('/').catch(() => {})
					})
				}
			}
		}
	},
	beforeUnmount() {
		if (this._redirectCheckTimer) {
			clearTimeout(this._redirectCheckTimer)
			this._redirectCheckTimer = null
		}
	}
}
</script>
<style lang="stylus">
.c-room-header
	flex: auto
	display: flex
	flex-direction: column
	background-color: $clr-white
	min-height: 0
	min-width: 0
	> .ui-page-header
		justify-content: space-between
		.btn-back
			icon-button-style(style: clear)
			flex: none
		.room-info
			padding: 0 12px
			flex: 1
			display: flex
			align-items: baseline
			min-width: 0
			.room-name
				ellipsis()
				font-size: 24px
				line-height: 56px
				font-weight: 600
				// TODO decopypaste
				.emoji
					display: inline-block
					vertical-align: middle
					width: 36px
					height: @width
					&.needs-space
						margin-right: 8px
			.room-session
				margin-left: 8px
				font-size: 18px
				ellipsis()
			+below('m')
				padding: 0 4px 0 0
				.room-name
					font-size: 16px
					line-height: 40px
					.emoji
						width: 22px
						height: @width
						&.needs-space
							margin-right: 4px
				.room-session
					font-size: 13px
		.actions
			flex: none
			display: flex
			align-items: center
			gap: 8px
			.bunt-icon-button
				icon-button-style(style: clear)
		+below('m')
			padding: 0 8px 0 2px
			height: 44px
			min-height: 44px
			gap: 2px
			> .bunt-icon-button:first-child
				margin-right: 0
			.btn-back
				width: 32px !important
				height: 32px !important
				min-width: 32px !important
				padding: 0 !important
				.mdi
					font-size: 20px
</style>
