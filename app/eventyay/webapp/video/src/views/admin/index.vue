<template lang="pug">
.c-admin-overview(v-scrollbar.y="")
	.overview-header.header-nav
		.navigation
			.navigation-title
				h2 {{ $t('Video dashboard') }}
				.dashboard-header-extra(v-if="dashboardSubtitle") {{ dashboardSubtitle }}
			organiser-module-nav

	.stats-grid
		.stat-card
			.stat-icon.stages
				i.mdi.mdi-video-vintage
			.stat-content
				.stat-value {{ stageRooms.length }}
				.stat-label {{ $t('Stages & Streams') }}
		.stat-card
			.stat-icon.rooms
				i.mdi.mdi-door-open
			.stat-content
				.stat-value {{ regularRooms.length }}
				.stat-label {{ $t('Rooms') }}
		.stat-card
			.stat-icon.viewers
				i.mdi.mdi-account-group
			.stat-content
				.stat-value {{ totalViewersCount }}
				.stat-label {{ $t('Active Viewers') }}
		.stat-card(v-if="(hasPermission('world:announce') || isAdminMode) && Boolean(liveFeatures.announcements)")
			.stat-icon.announcements
				i.mdi.mdi-bullhorn
			.stat-content
				.stat-value {{ announcementsList.length }}
				.stat-label {{ $t('Announcements') }}

	.section-block
		.section-header
			h2 {{ $t('Quick Actions') }}
		.quick-actions-grid
			router-link.action-card(:to="{name: 'admin:rooms:index'}", v-if="hasPermission('room:update') || hasPermission('world:rooms.create.stage') || isAdminMode")
				.card-icon
					i.mdi.mdi-door-open
				.card-details
					.card-title {{ $t('Rooms & Stages') }}
					.card-desc {{ $t('Create, configure and manage video rooms') }}
			router-link.action-card(:to="{name: 'admin:interpretation'}", v-if="(hasPermission('world:update') || isAdminMode) && isInterpretationEnabled")
				.card-icon
					i.mdi.mdi-translate
				.card-details
					.card-title {{ $t('Interpretation') }}
					.card-desc {{ $t('A plugin for live interpretation of video streams') }}
			router-link.action-card(:to="{name: 'admin:announcements'}", v-if="(hasPermission('world:announce') || isAdminMode) && Boolean(liveFeatures.announcements)")
				.card-icon
					i.mdi.mdi-bullhorn
				.card-details
					.card-title {{ $t('Announcements') }}
					.card-desc {{ $t('Broadcast announcements to all attendees') }}
			router-link.action-card(:to="{name: 'admin:users'}", v-if="hasPermission('world:users.list') || isAdminMode")
				.card-icon
					i.mdi.mdi-account-multiple
				.card-details
					.card-title {{ $t('User Management') }}
					.card-desc {{ $t('View attendees, grant roles, and moderate') }}
			router-link.action-card(:to="{name: 'admin:config'}", v-if="hasPermission('world:update') || hasPermission('world:rooms.create.stage') || hasPermission('world:rooms.create.bbb') || isAdminMode")
				.card-icon
					i.mdi.mdi-cog-outline
				.card-details
					.card-title {{ $t('Video settings') }}
					.card-desc {{ $t('Manage live features, statistics and integrations') }}
			router-link.action-card(:to="{name: 'admin:chat:index'}", v-if="(hasPermission('room:update') || hasPermission('world:rooms.create.chat') || isAdminMode) && liveFeatures.chat_rooms")
				.card-icon
					i.mdi.mdi-chat-processing
				.card-details
					.card-title {{ $t('Chat rooms') }}
					.card-desc {{ $t('Configure public and private chat channels') }}
			router-link.action-card(:to="{name: 'admin:kiosks:index'}", v-if="(hasPermission('world:kiosks.manage') || isAdminMode) && liveFeatures.kiosks")
				.card-icon
					i.mdi.mdi-monitor-dashboard
				.card-details
					.card-title {{ $t('Kiosks') }}
					.card-desc {{ $t('Manage display kiosks and terminals') }}
			router-link.action-card(:to="{name: 'admin:reports'}", v-if="hasPermission('world:graphs') || isAdminMode")
				.card-icon
					i.mdi.mdi-file-chart-outline
				.card-details
					.card-title {{ $t('Reports') }}
					.card-desc {{ $t('Download analytics, session and attendee data') }}

	.section-block
		.section-header
			h2 {{ $t('Live Rooms & Streams') }}
			router-link.btn-table-action(:to="{name: 'admin:rooms:index'}", v-if="hasPermission('room:update') || hasPermission('world:rooms.create.stage') || isAdminMode") {{ $t('View all rooms') }}
		.rooms-table-card
			.table-responsive
				table.overview-table(v-if="allRooms.length")
					thead
						tr
							th {{ $t('Room Name') }}
							th {{ $t('Type') }}
							th {{ $t('Viewers') }}
							th.actions-col {{ $t('Actions') }}
					tbody
						tr(v-for="room in allRooms", :key="room.id")
							td.room-name-cell(:data-label="$t('Room Name')")
								span.room-title(v-html="$emojify(room.name)")
							td(:data-label="$t('Type')") {{ getRoomTypeLabel(room) }}
							td(:data-label="$t('Viewers')") {{ getRoomViewerCount(room) }}
							td.actions-col(:data-label="$t('Actions')")
								router-link.btn-table-action(:to="{name: 'admin:rooms:item', params: {roomId: room.id}}", v-if="hasPermission('room:update') || isAdminMode")
									i.mdi.mdi-pencil(aria-hidden="true")
									span {{ $t('Edit') }}
								router-link.btn-table-action(:to="{name: 'room', params: {roomId: room.id}}")
									i.mdi.mdi-eye-outline(aria-hidden="true")
									span {{ $t('Public Preview') }}
			.empty-state(v-if="!allRooms.length")
				p {{ $t('No rooms created yet.') }}
				router-link.btn-primary(:to="{name: 'admin:rooms:index'}", v-if="hasPermission('room:update') || hasPermission('world:rooms.create.stage') || isAdminMode") {{ $t('Create First Room') }}

	.section-block(v-if="announcementsList.length && (hasPermission('world:announce') || isAdminMode) && Boolean(liveFeatures.announcements)")
		.section-header
			h2 {{ $t('Recent Announcements') }}
			router-link.section-link(:to="{name: 'admin:announcements'}", v-if="(hasPermission('world:announce') || isAdminMode) && Boolean(liveFeatures.announcements)")
				span {{ $t('Manage announcements') }}
				i.mdi.mdi-chevron-right(aria-hidden="true")
		.announcements-card
			.announcement-item(v-for="item in announcementsList.slice(0, 4)", :key="item.id")
				.announcement-icon
					i.mdi.mdi-bullhorn-outline
				.announcement-body
					.announcement-text {{ item.text }}
					.announcement-meta(v-if="item.show_until")
						span {{ $t('Active until:') }} {{ formatTime(item.show_until) }}

	.section-block.recent-activity(v-if="canViewActivity")
		.section-header
			h2
				i.mdi.mdi-history(aria-hidden="true")
				span {{ $t('Recent video activity') }}
		.activity-card
			.activity-state(v-if="activityLoading && recentActivity === null", role="status")
				bunt-progress-circular(size="small", :aria-label="$t('Loading')")
			.activity-state.error-state(v-else-if="activityError")
				p {{ $t('Failed to load recent activity') }}
				button.btn-table-action(type="button", @click="loadRecentActivity") {{ $t('Retry') }}
			.activity-state(v-else-if="!recentActivityRows.length")
				p {{ $t('No video activity yet.') }}
			.table-responsive(v-else)
				table.overview-table.activity-table
					thead
						tr
							th {{ $t('When') }}
							th {{ $t('User') }}
							th {{ $t('Type') }}
							th {{ $t('Reference') }}
							th {{ $t('Message') }}
					tbody
						tr(v-for="row in recentActivityRows", :key="row.id")
							td.activity-when(:data-label="$t('When')", :title="row.fullTimestamp") {{ row.when }}
							td.activity-user(:data-label="$t('User')", :class="{muted: !row.hasUser}") {{ row.user }}
							td(:data-label="$t('Type')")
								span.activity-badge(:class="`type-${row.category}`")
									i.mdi(:class="row.icon", aria-hidden="true")
									span {{ row.categoryLabel }}
							td.activity-ref(:data-label="$t('Reference')", :class="{muted: !row.reference}") {{ row.reference || '–' }}
							td.activity-msg(:data-label="$t('Message')") {{ row.message }}
		router-link.section-link.view-all-activity(:to="{name: 'admin:logs'}")
			span {{ $t('View all activity') }}
			i.mdi.mdi-chevron-right(aria-hidden="true")
</template>
<script>
import { mapState, mapGetters } from 'vuex'
import moment from 'lib/timetravelMoment'
import api from 'lib/api'
import { inferRoomType, inferType, isChatManagedRoom } from 'lib/room-types'
import { getVideoProviderByRoomTypeId, isRoomListedForOrganizer } from 'lib/video-providers'
import OrganiserModuleNav from 'components/OrganiserModuleNav'
import { auditUserLabel, describeAuditEntry, latestEntries } from 'lib/audit-log-display'

const RECENT_ACTIVITY_LIMIT = 10
const USER_REFERENCE_TYPES = new Set([
	'auth.user.traits.changed',
	'auth.user.profile.changed',
	'auth.user.pretalx_id.changed',
	'auth.user.banned',
	'auth.user.deleted',
	'auth.user.silenced',
	'auth.user.reactivated',
	'auth.user.blocked',
	'auth.user.unblocked'
])

export default {
	name: 'VideoOrganiserOverview',
	components: { OrganiserModuleNav },
	data() {
		return {
			configuredRooms: null,
			recentActivity: null,
			activityLoading: false,
			activityError: false,
			activityRequestId: 0,
			referencedUserNames: {}
		}
	},
	watch: {
		connected(connected) {
			if (connected) {
				this.loadConfiguredRooms()
				this.loadRecentActivity()
			}
		},
		rooms(storeRooms) {
			if (!this.$store.state.connected || !Array.isArray(this.configuredRooms) || !Array.isArray(storeRooms)) return
			const listed = this.configuredRooms.map(room => String(room.id)).join()
			const live = storeRooms.map(room => String(room.id)).join()
			if (listed !== live) this.loadConfiguredRooms()
		}
	},
	created() {
		this.loadConfiguredRooms()
		this.loadRecentActivity()
	},
	beforeUnmount() {
		// Ignore responses that arrive after the dashboard is left.
		this.activityRequestId++
	},
	computed: {
		...mapState(['world', 'connected', 'rooms', 'roomViewers']),
		...mapGetters(['hasPermission', 'isAdminMode']),
		liveFeatures() {
			return Object.assign({
				chat_rooms: false,
				kiosks: false,
				direct_messaging: false,
				announcements: false
			}, this.world?.live_features || window.eventyay?.liveFeatures || {})
		},
		videoProvidersConfig() {
			return this.world?.video_providers || (typeof window !== 'undefined' && window.eventyay?.video_providers) || null
		},
		sourceRooms() {
			const live = this.rooms || []
			const liveById = Object.fromEntries(live.map(room => [String(room.id), room]))
			const base = Array.isArray(this.configuredRooms) ? this.configuredRooms : live
			return base.map(room => {
				const liveRoom = liveById[String(room.id)]
				if (!liveRoom) return room
				return {
					...room,
					name: liveRoom.name ?? room.name,
					users: liveRoom.users
				}
			})
		},
		allRooms() {
			return this.sourceRooms.filter(room => !isChatManagedRoom(room) && isRoomListedForOrganizer(room, this.videoProvidersConfig, this.isAdminMode))
		},
		stageRooms() {
			return this.allRooms.filter(room => {
				const modules = Array.isArray(room.module_config) ? room.module_config : room.modules
				const inferred = Array.isArray(modules) ? inferType({ module_config: modules }) : inferRoomType(room)
				if (inferred?.id === 'stage') return true
				return Array.isArray(modules) && modules.some(module => {
					const type = module?.type || ''
					return type === 'livestream.native' || type === 'livestream.youtube' || type === 'livestream.iframe' || type.startsWith('livestream.')
				})
			})
		},
		regularRooms() {
			const stageIds = new Set(this.stageRooms.map(r => r.id))
			return this.allRooms.filter(room => !stageIds.has(room.id))
		},
		totalViewersCount() {
			if (!this.allRooms.length) return 0
			let count = 0
			for (const room of this.allRooms) {
				if (typeof room.users === 'number') {
					count += room.users
				}
			}
			return count
		},
		announcementsList() {
			return this.$store.getters['announcement/announcements'] || []
		},
		interpretationUrl() {
			return window.eventyay?.interpretationUrl || '#'
		},
		isInterpretationEnabled() {
			return this.$store.getters.isInterpretationEnabled
		},
		eventDateRange() {
			const dateFrom = this.world?.date_from || (typeof window !== 'undefined' && window.eventyay?.eventDates?.date_from)
			const dateTo = this.world?.date_to || (typeof window !== 'undefined' && window.eventyay?.eventDates?.date_to)
			if (!dateFrom) return ''
			const fromMoment = moment(dateFrom)
			if (!dateTo || fromMoment.isSame(moment(dateTo), 'day')) {
				return fromMoment.format('ll')
			}
			const toMoment = moment(dateTo)
			if (fromMoment.isSame(toMoment, 'month')) {
				return `${fromMoment.format('MMM. Do')} – ${toMoment.format('Do, YYYY')}`
			}
			if (fromMoment.isSame(toMoment, 'year')) {
				return `${fromMoment.format('MMM. Do')} – ${toMoment.format('MMM. Do, YYYY')}`
			}
			return `${fromMoment.format('ll')} – ${toMoment.format('ll')}`
		},
		dashboardSubtitle() {
			const title = this.world?.title ? this.$localize(this.world.title) : ''
			const dates = this.eventDateRange
			if (title && dates) return `${title} · ${dates}`
			return title || dates || ''
		},
		// Same requirement as the admin:logs route guard; the backend additionally
		// enforces EVENT_UPDATE on event.auditlog.list.
		canViewActivity() {
			return this.hasPermission('world:update') || this.isAdminMode
		},
		activityRoomNames() {
			const names = {}
			for (const room of this.sourceRooms) {
				const name = typeof room.name === 'string' ? room.name : this.$localize(room.name)
				if (name) names[String(room.id)] = name
			}
			return names
		},
		recentActivityRows() {
			const t = (key, params) => this.$t(key, params)
			return latestEntries(this.recentActivity, RECENT_ACTIVITY_LIMIT).map(entry => {
				const description = describeAuditEntry(entry, {
					t,
					localize: value => this.$localize(value),
					roomNames: this.activityRoomNames,
					userNames: this.referencedUserNames
				})
				const timestamp = moment(entry.timestamp)
				return {
					id: entry.id,
					when: timestamp.isValid() ? timestamp.format('L LT') : '–',
					fullTimestamp: timestamp.isValid() ? timestamp.format('LLLL') : '',
					user: auditUserLabel(entry.user, t),
					hasUser: Boolean(entry.user),
					...description
				}
			})
		},
	},
	methods: {
		async loadConfiguredRooms() {
			if (!this.$store.state.connected) return
			if (!this.hasPermission('room:update') && !this.isAdminMode) return
			try {
				const listed = await api.call('room.config.list')
				this.configuredRooms = Array.isArray(listed) ? listed : null
			} catch (error) {
				console.error('Failed to load room configs for the dashboard', error)
			}
		},
		async loadRecentActivity() {
			if (!this.$store.state.connected || !this.canViewActivity) return
			const requestId = ++this.activityRequestId
			this.activityLoading = true
			this.activityError = false
			try {
				const res = await api.call('event.auditlog.list', {
					page: 1,
					page_size: RECENT_ACTIVITY_LIMIT,
					order: 'desc'
				})
				if (requestId !== this.activityRequestId) return
				this.recentActivity = Array.isArray(res?.results) ? res.results : []
				this.loadReferencedUsers(this.recentActivity)
			} catch (error) {
				if (requestId !== this.activityRequestId) return
				console.error('Failed to load recent video activity', error)
				this.activityError = true
			} finally {
				if (requestId === this.activityRequestId) this.activityLoading = false
			}
		},
		async loadReferencedUsers(entries) {
			// Resolve display names of users targeted by user/moderation actions.
			// Best effort: on failure the Reference column just shows a dash.
			const ids = [...new Set(entries
				.filter(entry => USER_REFERENCE_TYPES.has(entry.type) && entry.data?.object != null)
				.map(entry => String(entry.data.object)))]
			if (!ids.length) return
			try {
				const users = await api.call('user.fetch', { ids })
				const names = {}
				for (const [id, user] of Object.entries(users || {})) {
					const name = user?.profile?.display_name
					if (typeof name === 'string' && name.trim()) names[String(id)] = name.trim()
				}
				this.referencedUserNames = names
			} catch (error) {
				console.warn('Could not resolve users referenced in recent activity', error)
			}
		},
		getRoomTypeLabel(room) {
			const modules = Array.isArray(room.module_config) ? room.module_config : room.modules
			const inferred = Array.isArray(modules)
				? inferType({ module_config: modules })
				: inferRoomType(room)
			const provider = getVideoProviderByRoomTypeId(inferred?.id)
			if (provider && provider.id !== 'stream') return this.$t(provider.shortLabel)
			if (inferred?.name) return this.$t(inferred.name)
			return this.$t('Room')
		},
		getRoomViewerCount(room) {
			if (typeof room.users === 'number') return room.users
			if (typeof room.users === 'string') return room.users
			return 0
		},
		formatTime(timestamp) {
			if (!timestamp) return ''
			return moment(timestamp).format('LLL')
		}
	}
}
</script>
<style lang="stylus">
.c-admin-overview
	display: flex
	flex-direction: column
	flex: auto
	background-color: #ffffff
	min-height: 0
	min-width: 0
	width: 100%
	height: 100%
	box-sizing: border-box
	padding: 18px 44px

	+below('m')
		padding: 16px

	.overview-header
		margin-bottom: 24px
		+below('m')
			margin-bottom: 20px

		.navigation
			display: flex
			flex-wrap: nowrap
			align-items: flex-start
			justify-content: space-between
			gap: 16px
			width: 100%
			+below('m')
				flex-wrap: wrap

			.c-organiser-module-nav
				flex: none
				align-self: flex-start
				margin-top: 8px
				+below('m')
					order: -1
					flex: 1 0 100%
					margin-top: 0

		.navigation-title
			flex: 1 1 auto
			min-width: 0
			text-align: left
			h2
				font-size: 30px
				font-weight: 500
				line-height: 1.35
				color: #000000
				margin: 0 0 0.5rem 0
				padding-top: 8px
				padding-bottom: 0.12em
				overflow: visible
				overflow-wrap: break-word

		.dashboard-header-extra
			font-size: 16px
			font-weight: 400
			color: #6c757d
			margin-top: 0

	.stats-grid
		display: grid
		grid-template-columns: repeat(auto-fit, minmax(200px, 1fr))
		gap: 14px
		margin-bottom: 24px
		+below('m')
			grid-template-columns: 1fr 1fr
			gap: 12px
			margin-bottom: 20px

		.stat-card
			display: flex
			align-items: center
			gap: 14px
			padding: 16px 18px
			background-color: #ffffff
			border-radius: 4px
			border: 1px solid #e7e7e7
			box-shadow: 0 1px 2px rgba(0, 0, 0, 0.03)
			+below('m')
				padding: 14px 14px
				gap: 12px


			.stat-icon
				display: flex
				align-items: center
				justify-content: center
				width: 44px
				height: 44px
				border-radius: 4px
				font-size: 22px
				background-color: var(--clr-primary-alpha-18, rgba(33, 133, 208, 0.12))
				color: var(--color-primary, #2185d0)

			.stat-content
				.stat-value
					font-size: 22px
					font-weight: 700
					color: #0f172a
					line-height: 1.2

				.stat-label
					font-size: 12.5px
					font-weight: 500
					color: #64748b
					margin-top: 2px

	.section-block
		margin-bottom: 24px
		+below('m')
			margin-bottom: 22px

		.section-header
			display: flex
			align-items: center
			justify-content: space-between
			margin-bottom: 12px
			gap: 8px
			+below('s')
				flex-direction: column
				align-items: stretch
				margin-bottom: 14px

			h2
				font-size: 16px
				font-weight: 700
				color: #1e293b
				margin: 0
				min-width: 0

			.section-link
				display: inline-flex
				align-items: center
				gap: 4px
				font-size: 13px
				font-weight: 600
				color: #0284c7
				text-decoration: none
				white-space: nowrap

				&:hover
					color: #0369a1
					text-decoration: underline

		.quick-actions-grid
			display: grid
			grid-template-columns: repeat(4, 1fr)
			gap: 14px

			+below('l')
				grid-template-columns: repeat(2, 1fr)

			+below('m')
				grid-template-columns: 1fr
				gap: 12px

			.action-card
				display: flex
				align-items: flex-start
				gap: 12px
				padding: 14px 16px
				background-color: #ffffff
				border-radius: 4px
				border: 1px solid #e7e7e7
				text-decoration: none
				transition: border-color 0.15s ease, box-shadow 0.15s ease, transform 0.15s ease
				+below('m')
					padding: 16px
					gap: 14px

				.card-icon
					display: flex
					align-items: center
					justify-content: center
					width: 36px
					height: 36px
					border-radius: 4px
					background-color: var(--clr-primary-alpha-18, rgba(33, 133, 208, 0.12))
					color: var(--color-primary, #2185d0)
					font-size: 18px
					flex-shrink: 0
					+below('m')
						width: 40px
						height: 40px
						font-size: 20px

				.card-details
					min-width: 0
					.card-title
						font-size: 14px
						font-weight: 600
						color: #1e293b
						margin-bottom: 2px
						+below('m')
							font-size: 15px
							margin-bottom: 4px

					.card-desc
						font-size: 12px
						color: #64748b
						line-height: 1.35
						+below('m')
							font-size: 13px
							line-height: 1.4

				&:hover
					border-color: #cbd5e1
					box-shadow: 0 3px 6px -1px rgba(0, 0, 0, 0.06)
					transform: translateY(-1px)

					.card-icon
						background-color: var(--clr-primary-alpha-18, rgba(33, 133, 208, 0.2))
						color: var(--color-primary, #2185d0)

	.rooms-table-card
		background-color: #ffffff
		overflow: hidden
		min-width: 0

	.announcements-card
		background-color: #ffffff
		border-radius: 4px
		border: 1px solid #e7e7e7
		overflow: hidden

	.table-responsive
		overflow-x: auto
		-webkit-overflow-scrolling: touch
		min-width: 0

	.overview-table
		width: 100%
		border-collapse: collapse
		text-align: left

		th
			padding: 0 16px
			height: 44px
			font-size: 14px
			font-weight: 700
			text-transform: none
			letter-spacing: normal
			color: #333333
			background-color: #ffffff
			border-bottom: 2px solid #e7e7e7

		td
			padding: 0 16px
			height: 48px
			font-size: 14px
			color: #333333
			border-bottom: 1px solid #e7e7e7
			vertical-align: middle

		tbody tr:hover td
			background-color: #f5f5f5

		.room-title
			font-weight: 400
			color: #333333
			overflow-wrap: anywhere

		.actions-col
			text-align: right
			white-space: nowrap

		+below('s')
			display: block
			width: 100%

			thead
				display: none

			tbody
				display: flex
				flex-direction: column
				gap: 12px

			tr
				display: block
				margin: 0
				padding: 0
				border: 1px solid #e7e7e7
				border-radius: 4px
				background-color: #ffffff
				overflow: hidden

			td
				display: flex
				align-items: center
				justify-content: flex-end
				flex-wrap: wrap
				gap: 8px
				height: auto
				min-height: 40px
				padding: 10px 12px
				border-bottom: 1px solid #eeeeee
				text-align: right

				&:last-child
					border-bottom: none

				&::before
					content: attr(data-label)
					flex: 0 0 auto
					max-width: 45%
					margin-right: auto
					text-align: left
					font-size: 13px
					font-weight: 600
					color: #6c757d

			.room-name-cell
				.room-title
					font-weight: 600
					text-align: right

			.actions-col
				white-space: normal
				justify-content: flex-end
				gap: 6px

				.btn-table-action
					margin-left: 0
					flex: none
					height: 28px
					padding: 0 8px
					font-size: 12px

					.mdi
						font-size: 14px

	.btn-table-action
		display: inline-flex
		align-items: center
		justify-content: center
		gap: 4px
		margin-left: 8px
		height: 32px
		padding: 0 10px
		border: 1px solid var(--color-primary, #2185d0)
		border-radius: 4px
		background-color: #ffffff
		box-sizing: border-box
		font-size: 13px
		font-weight: 600
		line-height: 1
		text-decoration: none
		color: var(--color-primary, #2185d0)
		white-space: nowrap

		.mdi
			font-size: 16px

		&:hover
			background-color: var(--color-primary, #2185d0)
			color: #ffffff

	.section-header .btn-table-action
		margin-left: 0
		+below('s')
			width: 100%
			height: 32px
			font-size: 13px
	.empty-state
		padding: 32px 16px
		text-align: center
		color: #64748b

		p
			margin-bottom: 12px
			font-size: 13.5px

		.btn-primary
			display: inline-flex
			align-items: center
			gap: 6px
			padding: 6px 14px
			border-radius: 6px
			background-color: #0284c7
			color: #ffffff
			font-size: 13px
			font-weight: 600
			text-decoration: none

			&:hover
				background-color: #0369a1

	.announcements-card
		padding: 4px 16px

		.announcement-item
			display: flex
			align-items: flex-start
			gap: 12px
			padding: 10px 0
			border-bottom: 1px solid #f1f5f9

			&:last-child
				border-bottom: none

			.announcement-icon
				display: flex
				align-items: center
				justify-content: center
				width: 30px
				height: 30px
				border-radius: 6px
				background-color: #fff7ed
				color: #ea580c
				font-size: 15px
				flex-shrink: 0

			.announcement-body
				flex: auto

				.announcement-text
					font-size: 13.5px
					font-weight: 500
					color: #1e293b
					line-height: 1.4

				.announcement-meta
					font-size: 11.5px
					color: #94a3b8
					margin-top: 3px

	.recent-activity
		.section-header h2
			display: inline-flex
			align-items: center
			gap: 6px

			.mdi
				color: #64748b
				font-size: 18px

		.activity-card
			background-color: #ffffff
			min-width: 0

		.activity-state
			display: flex
			flex-direction: column
			align-items: center
			gap: 10px
			padding: 24px 16px
			color: #64748b
			font-size: 13.5px

			p
				margin: 0

			&.error-state
				color: var(--clr-danger, #b23e65)

			.btn-table-action
				margin-left: 0
				cursor: pointer

		.activity-table
			td
				font-size: 13px
				height: auto
				padding-top: 10px
				padding-bottom: 10px

			.activity-when
				white-space: nowrap
				color: #475569

			.activity-ref
				color: var(--color-primary, #2185d0)
				font-weight: 500
				overflow-wrap: anywhere

			.activity-msg
				overflow-wrap: anywhere

			.muted
				color: #94a3b8
				font-weight: 400

			+above('s')
				min-width: 640px

		.activity-badge
			display: inline-flex
			align-items: center
			gap: 4px
			padding: 2px 8px
			border-radius: 12px
			font-size: 11px
			font-weight: 600
			white-space: nowrap
			background-color: #f3f4f6
			color: #64748b

			.mdi
				font-size: 13px

			&.type-room
				background-color: #e0f2fe
				color: #0369a1

			&.type-event
				background-color: #ede9fe
				color: #6d28d9

			&.type-access
				background-color: #fef3c7
				color: #b45309

			&.type-user
				background-color: #dcfce7
				color: #15803d

			&.type-moderation
				background-color: #fee2e2
				color: #b91c1c

			&.type-chat
				background-color: #e0e7ff
				color: #4338ca

		.view-all-activity
			margin-top: 12px
</style>
