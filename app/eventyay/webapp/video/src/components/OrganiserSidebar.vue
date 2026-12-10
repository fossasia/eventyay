<template lang="pug">
aside.c-organiser-sidebar(
	:class="{'sidebar-collapsed': collapsed, 'sidebar-collapse-snap': isTogglingCollapse, 'sidebar-mobile-open': showMobile && !snapBack}",
	:style="sidebarStyle",
	role="navigation",
	:aria-label="$t('Video Organiser Navigation')",
	@pointerdown="onPointerdown",
	@pointermove="onPointermove",
	@pointerup="onPointerup",
	@pointercancel="onPointercancel"
)
		.startpage-sidebar-inner
			.startpage-sidebar-context
				a.dropdown-toggle(:href="commonAccountUrl", @click="onNavClick")
					span.fa-stack.context-icon-badge
						i.mdi.mdi-video-vintage
					.context-indicator
						span.context-name(v-if="world && world.title", v-html="$emojify(world.title)")
						span.context-name(v-else) {{ $t('Video Management') }}
						span.context-meta {{ eventDateSubtitle }}
				bunt-icon-button.btn-close-mobile(
					v-if="$mq.below.m",
					icon="close",
					:aria-label="$t('Close sidebar')",
					@click="$emit('close')"
				)

			ul.startpage-sidebar-nav(role="group", :aria-label="$t('Organiser Navigation')")
				//- 1. Overview
				li
					router-link.nav-link(:to="{name: 'organizer'}", exact, @click="onNavClick")
						span.fa.mdi.mdi-view-dashboard-outline(aria-hidden="true")
						span.sidebar-text {{ $t('Video Overview') }}

				//- 2. Rooms & Stages (collapsible)
				li.nav-fold(v-if="hasPermission('room:update') || hasPermission('world:rooms.create.stage') || isAdminMode")
					.has-children
						router-link.nav-link.nav-link-inner(
							:to="{name: 'admin:rooms:index'}",
							active-class="nav-link-parent",
							exact-active-class="nav-link-parent",
							@click="onNavClick"
						)
							span.fa.mdi.mdi-door-open(aria-hidden="true")
							span.sidebar-text {{ $t('Rooms & Stages') }}
						button.arrow-btn(type="button", :aria-expanded="String(openFolds.rooms)", @click.stop="toggleFold('rooms')")
							i.fa.fa-angle-down(aria-hidden="true")
					transition(name="fold")
						.nav-sub-list(v-show="openFolds.rooms")
							router-link.nav-link.nav-link-second-level(
								:to="{name: 'admin:rooms:index'}",
								:class="{active: $route.name === 'admin:rooms:index'}",
								@click="onNavClick"
							)
								span {{ $t('All Rooms') }}
							router-link.nav-link.nav-link-second-level(
								v-for="room of individualRooms",
								:key="room.id",
								:to="getRoomTargetRoute(room)",
								:class="{active: ($route.name === 'room:manage' || $route.name === 'admin:rooms:item') && String($route.params.roomId) === String(room.id), 'is-disabled-room': isRoomDisabled(room)}",
								:title="$localize(room.name)",
								@click="onNavClick"
							)
								span.room-name(v-html="$emojify(room.name)")
								span.room-disabled-icon(v-if="isRoomDisabled(room)", :aria-label="$t('This feature is no longer available')")
									i.mdi.mdi-cancel(aria-hidden="true")
							router-link.nav-link.nav-link-second-level.nav-link-add(:to="{name: 'admin:rooms:new'}", @click="onNavClick")
								span.mdi.mdi-plus(aria-hidden="true")
								span {{ $t('New Room') }}

				//- Interpretation (shown only when plugin is enabled)
				li(v-if="(hasPermission('world:update') || isAdminMode) && isInterpretationEnabled")
					router-link.nav-link(:to="{name: 'admin:interpretation'}", @click="onNavClick")
						span.fa.mdi.mdi-translate(aria-hidden="true")
						span.sidebar-text {{ $t('Interpretation') }}

				//- 3. Chat rooms (collapsible, hidden if chat_rooms is disabled)
				li.nav-fold(v-if="(hasPermission('room:update') || hasPermission('world:rooms.create.chat') || isAdminMode) && liveFeatures.chat_rooms")
					.has-children
						router-link.nav-link.nav-link-inner(
							:to="{name: 'admin:chat:index'}",
							active-class="nav-link-parent",
							exact-active-class="nav-link-parent",
							@click="onNavClick"
						)
							span.fa.mdi.mdi-chat-processing-outline(aria-hidden="true")
							span.sidebar-text {{ $t('Chat rooms') }}
						button.arrow-btn(type="button", :aria-expanded="String(openFolds.chat)", @click.stop="toggleFold('chat')")
							i.fa.fa-angle-down(aria-hidden="true")
					transition(name="fold")
						.nav-sub-list(v-show="openFolds.chat")
							router-link.nav-link.nav-link-second-level(
								:to="{name: 'admin:chat:index'}",
								:class="{active: $route.name === 'admin:chat:index'}",
								@click="onNavClick"
							)
								span {{ $t('All Channels') }}
							router-link.nav-link.nav-link-second-level(
								v-for="channel of individualChannels",
								:key="channel.id",
								:to="{name: 'admin:chat:item', params: {roomId: channel.id}}",
								:class="{active: $route.name === 'admin:chat:item' && $route.params.roomId === channel.id}",
								@click="onNavClick"
							)
								span.room-name(v-html="$emojify(channel.name)")
							router-link.nav-link.nav-link-second-level.nav-link-add(:to="{name: 'admin:chat:new'}", @click="onNavClick")
								span.mdi.mdi-plus(aria-hidden="true")
								span {{ $t('New Channel') }}

				//- 4. Kiosks (collapsible, hidden if kiosks is disabled)
				li.nav-fold(v-if="(hasPermission('world:kiosks.manage') || isAdminMode) && liveFeatures.kiosks")
					.has-children
						router-link.nav-link.nav-link-inner(
							:to="{name: 'admin:kiosks:index'}",
							active-class="nav-link-parent",
							exact-active-class="nav-link-parent",
							@click="onNavClick"
						)
							span.fa.mdi.mdi-monitor-dashboard(aria-hidden="true")
							span.sidebar-text {{ $t('Kiosks') }}
						button.arrow-btn(type="button", :aria-expanded="String(openFolds.kiosks)", @click.stop="toggleFold('kiosks')")
							i.fa.fa-angle-down(aria-hidden="true")
					transition(name="fold")
						.nav-sub-list(v-show="openFolds.kiosks")
							router-link.nav-link.nav-link-second-level(
								:to="{name: 'admin:kiosks:index'}",
								:class="{active: $route.name === 'admin:kiosks:index'}",
								@click="onNavClick"
							)
								span {{ $t('All Kiosks') }}
							router-link.nav-link.nav-link-second-level(
								v-for="kiosk of individualKiosks",
								:key="kiosk.id",
								:to="{name: 'admin:kiosks:item', params: {kioskId: kiosk.id}}",
								:class="{active: $route.name === 'admin:kiosks:item' && $route.params.kioskId === kiosk.id}",
								@click="onNavClick"
							)
								span(v-html="$emojify(kiosk.profile?.display_name || kiosk.profile?.name || kiosk.id)")
							router-link.nav-link.nav-link-second-level.nav-link-add(:to="{name: 'admin:kiosks:new'}", @click="onNavClick")
								span.mdi.mdi-plus(aria-hidden="true")
								span {{ $t('New Kiosk') }}

				//- 5. Direct Messages (collapsible, hidden if direct_messaging is disabled)
				li.nav-fold(v-if="(hasPermission('world:chat.direct') || isAdminMode) && liveFeatures.direct_messaging")
					.has-children
						span.nav-link.nav-link-inner(@click="toggleFold('dms')")
							span.fa.mdi.mdi-account-multiple-outline(aria-hidden="true")
							span.sidebar-text {{ $t('Direct Messages') }}
						button.arrow-btn(type="button", :aria-expanded="String(openFolds.dms)", @click.stop="toggleFold('dms')")
							i.fa.fa-angle-down(aria-hidden="true")
					transition(name="fold")
						.nav-sub-list(v-show="openFolds.dms")
							router-link.nav-link.nav-link-second-level.nav-link-dm(
								v-for="channel of directMessageChannels",
								:key="channel.id",
								:to="{name: 'channel', params: {channelId: channel.id}}",
								:class="{active: channel.id === $route.params.channelId, unread: hasUnreadMessages(channel.id)}",
								@click="onNavClick"
							)
								span.mdi(aria-hidden="true", :class="call && call.channel === channel.id ? 'mdi-video-outline' : 'mdi-account-outline'")
								span {{ getDMChannelName(channel) }}
							button.nav-link.nav-link-second-level.nav-link-add(type="button", @click.prevent="showDMCreationPrompt = true; onNavClick()")
								span.mdi.mdi-plus(aria-hidden="true")
								span {{ $t('New Message') }}

				//- 6. Users
				li(v-if="hasPermission('world:users.list') || isAdminMode")
					router-link.nav-link(:to="{name: 'admin:users'}", @click="onNavClick")
						span.fa.mdi.mdi-account-multiple-outline(aria-hidden="true")
						span.sidebar-text {{ $t('Users') }}

				//- 7. Announcements
				li(v-if="(hasPermission('world:announce') || isAdminMode) && Boolean(liveFeatures.announcements)")
					router-link.nav-link(:to="{name: 'admin:announcements'}", @click="onNavClick")
						span.fa.mdi.mdi-bullhorn-outline(aria-hidden="true")
						span.sidebar-text {{ $t('Announcements') }}

				//- 8. Reports
				li(v-if="hasPermission('world:graphs') || isAdminMode")
					router-link.nav-link(:to="{name: 'admin:reports'}", :class="{active: isReportsActive}", @click="onNavClick")
						span.fa.mdi.mdi-file-chart-outline(aria-hidden="true")
						span.sidebar-text {{ $t('Reports') }}

				//- 9. Logs
				li(v-if="hasPermission('world:update') || isAdminMode")
					router-link.nav-link(:to="{name: 'admin:logs'}", :class="{active: isLogsActive}", @click="onNavClick")
						span.fa.mdi.mdi-history(aria-hidden="true")
						span.sidebar-text {{ $t('Logs') }}

				//- 10. Settings (formerly Video settings, now below Logs)
				li(v-if="hasPermission('world:update') || hasPermission('world:rooms.create.stage') || hasPermission('world:rooms.create.bbb') || isAdminMode")
					router-link.nav-link(:to="{name: 'admin:config'}", :class="{active: isConfigActive}", @click="onNavClick")
						span.fa.mdi.mdi-cog-outline(aria-hidden="true")
						span.sidebar-text {{ $t('Settings') }}

		teleport(to="body")
			transition(name="prompt")
				create-dm-prompt(v-if="showDMCreationPrompt && (hasPermission('world:chat.direct') || isAdminMode) && liveFeatures.direct_messaging", @close="showDMCreationPrompt = false")
</template>
<script>
import { mapState, mapGetters } from 'vuex'
import moment from 'lib/timetravelMoment'
import theme from 'theme'
import api from 'lib/api'
import { inferRoomType, isChatManagedRoom } from 'lib/room-types'
import { isRoomVisibleToAttendee } from 'lib/video-providers'
import CreateDmPrompt from 'components/CreateDmPrompt'

export default {
	name: 'OrganiserSidebar',
	components: { CreateDmPrompt },
	props: {
		collapsed: {
			type: Boolean,
			default: false
		},
		showMobile: {
			type: Boolean,
			default: false
		}
	},
	emits: ['close'],
	data() {
		return {
			theme,
			lastPointer: null,
			pointerMovementX: 0,
			snapBack: false,
			isTogglingCollapse: false,
			kiosks: [],
			showDMCreationPrompt: false,
			openFolds: {
				rooms: false,
				chat: false,
				kiosks: false,
				dms: false,
				config: false
			}
		}
	},
	computed: {
		...mapState(['world', 'rooms']),
		...mapGetters(['hasPermission', 'isAdminMode']),
		commonAccountUrl() {
			return window.eventyay?.commonAccountUrl || window.eventyay?.homeUrl || '/'
		},
		interpretationUrl() {
			return window.eventyay?.interpretationUrl || '#'
		},
		isInterpretationEnabled() {
			return this.$store.getters.isInterpretationEnabled
		},
		liveFeatures() {
			return Object.assign({
				chat_rooms: false,
				kiosks: false,
				direct_messaging: false,
				announcements: false
			}, this.world?.live_features || window.eventyay?.liveFeatures || {})
		},
		eventDateSubtitle() {
			const dateFrom = this.world?.date_from || window.eventyay?.eventDates?.date_from
			const dateTo = this.world?.date_to || window.eventyay?.eventDates?.date_to
			if (!dateFrom) return this.$t('Organizer account')
			const fromMoment = moment(dateFrom)
			if (!dateTo || fromMoment.isSame(moment(dateTo), 'day')) {
				return fromMoment.format('ll')
			}
			const toMoment = moment(dateTo)
			if (fromMoment.isSame(toMoment, 'month')) {
				return `${fromMoment.format('MMM D')} – ${toMoment.format('D, YYYY')}`
			}
			if (fromMoment.isSame(toMoment, 'year')) {
				return `${fromMoment.format('MMM D')} – ${toMoment.format('MMM D, YYYY')}`
			}
			return `${fromMoment.format('ll')} – ${toMoment.format('ll')}`
		},
		individualRooms() {
			if (!Array.isArray(this.rooms)) return []
			return this.rooms.filter(room => !isChatManagedRoom(room))
		},
		individualChannels() {
			if (!Array.isArray(this.rooms)) return []
			return this.rooms.filter(room => isChatManagedRoom(room))
		},
		individualKiosks() {
			return this.kiosks || []
		},
		isConfigActive() {
			return this.$route.name === 'admin:config'
		},
		isReportsActive() {
			return this.$route.name === 'admin:reports' || this.$route.name === 'admin:config:reports'
		},
		isLogsActive() {
			return this.$route.name === 'admin:logs' || this.$route.name === 'admin:config:audit-log'
		},
		call() {
			return this.$store.state.chat?.call
		},
		directMessageChannels() {
			if (!this.hasPermission('world:chat.direct') && !this.isAdminMode) {
				return []
			}
			return this.$store.getters['chat/directMessageChannels'] || []
		},
		notificationCount() {
			return this.$store.getters['chat/notificationCount']
		},
		sidebarStyle() {
			if (this.$mq?.above?.m) return null
			if (this.pointerMovementX === 0) return null
			return {
				transform: `translateX(${this.pointerMovementX}px)`
			}
		}
	},
	watch: {
		collapsed() {
			this.isTogglingCollapse = true
			this.$nextTick(() => {
				if (this.$el) {
					void this.$el.offsetWidth
				}
				this.isTogglingCollapse = false
			})
		},
		'$store.state.connected': {
			immediate: true,
			handler(connected) {
				if (connected) this.fetchKiosks()
			}
		},
		'$route.name': {
			immediate: true,
			handler(name) {
				if (!name) return
				if (name.startsWith('admin:rooms') || name === 'room:manage') this.openFolds.rooms = true
				if (name.startsWith('admin:chat')) this.openFolds.chat = true
				if (name.startsWith('admin:kiosks')) {
					this.openFolds.kiosks = true
					this.fetchKiosks()
				}
				if (name.startsWith('admin:config')) this.openFolds.config = true
			}
		}
	},
	created() {
		this.fetchKiosks()
	},
	methods: {
		isRoomDisabled(room) {
			if (!room) return false
			if (room.is_disabled) return true
			return !isRoomVisibleToAttendee(room, this.world?.video_providers)
		},
		getRoomTargetRoute(room) {
			if (!room) return { name: 'admin:rooms:index' }
			// inferRoomType reads room.modules (the store shape)
			const isConfigured = !!inferRoomType(room)
			if (isConfigured) {
				return { name: 'room:manage', params: { roomId: room.id } }
			}
			return { name: 'admin:rooms:item', params: { roomId: room.id } }
		},
		async fetchKiosks() {
			if (!this.liveFeatures.kiosks) return
			if (!this.hasPermission('world:kiosks.manage') && !this.isAdminMode) return
			try {
				const res = await api.call('user.list', {type: 'kiosk'})
				this.kiosks = res?.results || []
			} catch (e) {
				console.error('Failed to fetch kiosks for sidebar', e)
			}
		},
		toggleFold(key) {
			this.openFolds[key] = !this.openFolds[key]
			if (key === 'kiosks' && this.openFolds.kiosks) {
				this.fetchKiosks()
			}
		},
		onNavClick() {
			if (this.$mq?.below?.m) {
				this.$emit('close')
			}
		},
		hasUnreadMessages(channelId) {
			return this.notificationCount ? this.notificationCount(channelId) > 0 : false
		},
		getDMChannelName(channel) {
			return this.$store.getters['chat/directMessageChannelName'](channel) || this.$t('Unknown User')
		},
		onPointerdown(event) {
			if (this.$mq?.above?.m) return
			this.lastPointer = event.clientX
		},
		onPointermove(event) {
			if (this.$mq?.above?.m || this.lastPointer === null) return
			const diff = event.clientX - this.lastPointer
			this.pointerMovementX = Math.min(0, this.pointerMovementX + diff)
			this.lastPointer = event.clientX
		},
		onPointerup() {
			if (this.$mq?.above?.m || this.lastPointer === null) return
			this.lastPointer = null
			if (this.pointerMovementX < -80) {
				this.$emit('close')
				this.pointerMovementX = 0
			} else {
				this.snapBack = true
				this.$nextTick(() => {
					this.pointerMovementX = 0
					this.snapBack = false
				})
			}
		},
		onPointercancel() {
			this.lastPointer = null
			this.pointerMovementX = 0
		}
	}
}
</script>
<style lang="stylus">
@keyframes organiser-sidebar-hold-width
	from, to
		min-width: 250px

organiser-sidebar-peek()
	width: 250px
	overflow-y: auto
	overflow-x: hidden

	.startpage-sidebar-context
		.context-indicator
			display: flex

	.startpage-sidebar-nav
		.nav-link .sidebar-text
			display: block

		.nav-fold
			.has-children .arrow-btn
				display: flex

			.nav-sub-list
				display: flex

.c-organiser-sidebar
	background-color: #f8f8f8
	border-right: 1px solid #e7e7e7
	bottom: 0
	box-sizing: border-box
	display: flex
	flex-direction: column
	left: 0
	position: fixed
	top: 50px
	width: 250px
	z-index: 100
	user-select: none
	font-family: inherit
	font-size: 14px
	overflow-y: auto
	overflow-x: hidden

	+above('m')
		transform: translateX(0)
		box-shadow: none
		transition: none

		&.sidebar-collapsed
			width: 45px
			overflow: hidden

			.startpage-sidebar-context
				.context-indicator
					display: none
				.context-icon-badge
					margin-right: 0

			.startpage-sidebar-nav
				.nav-link .sidebar-text
					display: none

				.nav-fold
					.has-children .arrow-btn,
					.nav-sub-list
						display: none

			&:focus-within
				organiser-sidebar-peek()

	+below('m')
		z-index: 150
		width: min(260px, 85vw)
		box-shadow: 2px 0 5px rgba(0, 0, 0, 0.2)
		transform: translateX(-100%)
		transition: transform 0.2s cubic-bezier(0.4, 0, 0.2, 1)
		&.sidebar-mobile-open
			transform: translateX(0)

	.startpage-sidebar-inner
		display: flex
		flex-direction: column
		min-height: 100%
		padding: 0
		color: #334155

	.startpage-sidebar-context
		position: relative
		background: transparent

		.dropdown-toggle
			align-items: center
			background-color: transparent
			color: var(--color-primary, #2185d0)
			display: flex
			flex-direction: row
			height: 56px
			min-height: 56px
			padding: 8px 0 8px 4px
			text-decoration: none
			box-sizing: border-box
			white-space: nowrap
			overflow: hidden

			&:hover, &:focus
				background-color: var(--color-grey-pale, #eeeeee)
				color: var(--color-primary-text-dark, #145a8c)
				text-decoration: none

		.context-icon-badge
			width: 32px
			height: 32px
			border-radius: 50%
			background-color: var(--color-primary, #2185d0)
			color: #ffffff
			display: flex
			align-items: center
			justify-content: center
			flex-shrink: 0
			margin-right: 0
			font-size: 18px

		.context-indicator
			display: flex
			flex-direction: column
			flex-grow: 1
			min-width: 0
			margin-left: 6px
			overflow: hidden
			white-space: nowrap

		.context-name
			color: var(--color-primary, #2185d0)
			display: block
			font-size: 15px
			font-weight: 600
			line-height: 17px
			margin-bottom: 2px
			overflow: hidden
			text-overflow: ellipsis
			white-space: nowrap

		.context-meta
			font-size: 11px
			color: var(--color-text-lighter, #777777)
			line-height: 14px
			overflow: hidden
			text-overflow: ellipsis
			white-space: nowrap

		.btn-close-mobile
			position: absolute
			top: 10px
			right: 8px
			icon-button-style(color: #777777, style: clear)

	.startpage-sidebar-nav
		list-style: none
		margin: 0
		padding: 0
		display: flex
		flex-direction: column

		li
			border-top: 1px solid #e7e7e7
			margin: 0
			padding: 0
			position: relative

			&:last-child
				border-bottom: 1px solid #e7e7e7

		.nav-link
			align-items: center
			background: transparent
			border: none
			border-radius: 0
			box-shadow: none
			box-sizing: border-box
			color: var(--color-primary, #2185d0)
			display: flex
			font-size: 14px
			font-weight: normal
			height: 41px
			line-height: 20px
			margin: 0
			min-height: 41px
			outline: none
			padding: 10px 15px
			text-decoration: none
			white-space: nowrap
			width: 100%
			overflow: hidden
			transition: background-color 0.15s ease, color 0.15s ease

			.fa, .mdi
				align-items: center
				box-sizing: content-box
				display: inline-flex
				flex-shrink: 0
				font-size: 14px
				height: 14px
				justify-content: center
				line-height: 1
				margin: 0 5px 0 0
				text-align: center
				width: 14px
				color: inherit

			.sidebar-text
				display: block
				flex: 1 1 0
				min-width: 0
				overflow: hidden
				text-overflow: ellipsis
				white-space: nowrap

			&:hover
				background-color: var(--color-grey-pale, #eeeeee)
				border-radius: 0
				color: var(--color-primary-text-dark, #145a8c)
				text-decoration: none

			&:focus, &:focus-visible
				outline: none

			&.active, &.router-link-exact-active
				background-color: var(--color-grey-pale, #eeeeee)
				border-radius: 0
				color: var(--color-primary-text-dark, #145a8c)
				font-weight: normal

		.nav-fold
			display: flex
			flex-direction: column

			.has-children
				display: flex
				flex-direction: row
				align-items: stretch
				width: 100%
				min-width: 0

				.nav-link-inner
					flex: 1 1 0
					min-width: 0
					width: auto
					border: none
					border-radius: 0

					&:focus, &:focus-visible,
					&.active, &.router-link-exact-active, &.router-link-active, &.nav-link-parent
						background-color: transparent
						color: var(--color-primary, #2185d0)
						font-weight: normal
						outline: none

				.arrow-btn
					appearance: none
					background: transparent
					border: none
					border-radius: 0
					color: var(--color-primary, #2185d0)
					cursor: pointer
					display: flex
					align-items: center
					justify-content: center
					width: 40px
					min-height: 41px
					height: 41px
					padding: 0
					margin: 0
					outline: none
					flex-shrink: 0

					i, .fa
						font-size: 14px
						color: inherit
						transform: rotate(90deg)
						transition: transform 0.2s

					&[aria-expanded="true"] i, &[aria-expanded="true"] .fa
						transform: rotate(0)

					&:hover
						background-color: var(--color-grey-pale, #eeeeee)
						color: var(--color-primary-text-dark, #145a8c)

					&:focus-visible
						color: var(--color-primary-text-dark, #145a8c)
						background-color: var(--color-grey-pale, #eeeeee)
						outline: 2px solid var(--color-primary-text-dark, #145a8c)
						outline-offset: -2px

			.nav-sub-list
				display: flex
				flex-direction: column
				background: transparent
				min-width: 0

			.nav-link-second-level
				appearance: none
				border: none
				border-radius: 0
				cursor: pointer
				font-family: inherit
				text-align: left
				min-width: 0

				> .room-name, > span:first-child:not(.mdi)
					display: block
					box-sizing: border-box
					padding-left: 1.6em
					flex: 1 1 0
					min-width: 0
					overflow: hidden
					text-overflow: ellipsis
					white-space: nowrap

				.room-disabled-icon
					display: inline-flex
					align-items: center
					justify-content: center
					margin-left: 6px
					margin-right: 0
					flex-shrink: 0
					width: 20px
					height: 20px
					border-radius: 50%
					background-color: rgba(220, 38, 38, 0.12)
					color: #dc2626
					i
						font-size: 14px
						line-height: 1

				&.nav-link-add, &.nav-link-dm
					.mdi
						font-size: 14px
						padding-left: 0
						margin-left: 1.6em
						margin-right: 5px
						flex: none
						width: 14px
						height: 14px

					> span:last-child
						display: block
						flex: 1 1 0
						min-width: 0
						padding-left: 0
						overflow: hidden
						text-overflow: ellipsis
						white-space: nowrap

				&.nav-link-add
					font-style: italic

@media screen and (min-width: ($mq.measures.m + 1)) and (prefers-reduced-motion: no-preference)
	.c-organiser-sidebar.sidebar-collapsed
		transition: width 0.2s cubic-bezier(0.4, 0, 0.2, 1)
		overflow-x: hidden

		&.sidebar-collapse-snap
			transition: none

		&:focus-within .startpage-sidebar-inner
			animation: organiser-sidebar-hold-width 0.2s

@media screen and (min-width: ($mq.measures.m + 1)) and (hover: hover)
	.c-organiser-sidebar.sidebar-collapsed:hover
		organiser-sidebar-peek()

@media screen and (min-width: ($mq.measures.m + 1)) and (hover: hover) and (prefers-reduced-motion: no-preference)
	.c-organiser-sidebar.sidebar-collapsed:hover .startpage-sidebar-inner
		animation: organiser-sidebar-hold-width 0.2s

@media screen and (max-width: $mq.measures.m) and (prefers-reduced-motion: reduce)
	.c-organiser-sidebar
		transition: none

</style>
