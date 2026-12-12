<template lang="pug">
//- Same layout as "Recent talk activity" on the Talks dashboard.
section.c-recent-video-activity(v-if="rows.length")
	.activity-heading
		h2.activity-title
			i.mdi.mdi-history(aria-hidden="true")
			span {{ $t('Recent video activity') }}
	.activity-table-wrap
		table.activity-table
			thead
				tr
					th {{ $t('When') }}
					th {{ $t('User') }}
					th {{ $t('Type') }}
					th {{ $t('Reference') }}
					th {{ $t('Message') }}
			tbody
				tr(v-for="row in rows", :key="row.id")
					td.activity-when {{ row.when }}
					td {{ row.userName }}
					td
						span.activity-badge(:class="`type-${row.category}`")
							i.mdi(:class="row.badge.icon", aria-hidden="true")
							span {{ row.badge.label }}
					td
						router-link.activity-ref(v-if="row.link", :to="row.link") {{ row.reference }}
						span(v-else-if="row.reference") {{ row.reference }}
						span.activity-empty(v-else) -
					td.activity-msg {{ row.message }}
	router-link.activity-view-all(:to="{name: 'admin:logs'}") {{ $t('View all activity >') }}
</template>
<script>
import { mapState, mapGetters } from 'vuex'
import api from 'lib/api'
import moment from 'lib/timetravelMoment'
import { describeActivity, getActivityUserIds, getCategoryBadge } from 'lib/videoActivity'

const RECENT_ACTIVITY_LIMIT = 10

export default {
	name: 'RecentVideoActivity',
	data() {
		return {
			entries: null,
			usersById: {},
			loading: false
		}
	},
	computed: {
		...mapState(['connected', 'rooms']),
		...mapGetters(['hasPermission', 'isAdminMode']),
		canEditRooms() {
			return this.hasPermission('room:update') || this.isAdminMode
		},
		canViewUsers() {
			return this.hasPermission('world:users.list') || this.isAdminMode
		},
		rows() {
			if (!this.entries) return []
			const t = (key, params) => this.$t(key, params)
			return this.entries.map(entry => {
				const activity = describeActivity(entry, t)
				const row = {
					id: entry.id,
					when: moment(entry.timestamp).format('MMM D, HH:mm'),
					userName: entry.user?.profile?.display_name || '-',
					category: activity.category,
					badge: getCategoryBadge(activity.category, t),
					message: activity.message,
					reference: null,
					link: null
				}
				if (activity.roomId) {
					const room = (this.rooms || []).find(r => String(r.id) === activity.roomId)
					row.reference = this.$localize(room?.name || activity.roomName) || null
					if (room && row.reference && this.canEditRooms) {
						row.link = { name: 'admin:rooms:item', params: { roomId: room.id } }
					}
				} else if (activity.userId) {
					const user = this.usersById[activity.userId]
					row.reference = user?.profile?.display_name || null
					if (user && row.reference && this.canViewUsers) {
						row.link = { name: 'admin:user', params: { userId: user.id } }
					}
				}
				return row
			})
		}
	},
	watch: {
		connected(connected) {
			if (connected) this.load()
		}
	},
	created() {
		this.load()
	},
	methods: {
		async load() {
			if (!this.connected || this.loading) return
			this.loading = true
			try {
				const res = await api.call('event.auditlog.list', {
					page: 1,
					page_size: RECENT_ACTIVITY_LIMIT,
					order: 'desc'
				})
				const entries = (res?.results || []).slice(0, RECENT_ACTIVITY_LIMIT)
				await this.loadUsers(entries)
				this.entries = entries
			} catch (error) {
				console.error('Failed to load recent video activity', error)
			} finally {
				this.loading = false
			}
		},
		async loadUsers(entries) {
			const ids = getActivityUserIds(entries)
			if (!ids.length) return
			try {
				this.usersById = (await api.call('user.fetch', { ids })) || {}
			} catch (error) {
				// Names are only shown as a reference; the rows still say what happened.
				console.warn('Failed to load users for recent video activity', error)
			}
		}
	}
}
</script>
<style lang="stylus">
.c-recent-video-activity
	display: flex
	flex-direction: column
	margin-bottom: 24px
	padding: 16px 18px 18px
	background-color: #ffffff
	border: 1px solid #e5e7eb
	border-radius: 4px
	box-shadow: 0 1px 2px rgba(16, 24, 40, 0.04), 0 1px 3px rgba(16, 24, 40, 0.06)
	box-sizing: border-box

	.activity-heading
		display: flex
		align-items: center
		margin: -16px -18px 16px
		padding: 12px 18px
		background-color: #f8fafc
		border-bottom: 1px solid #e5e7eb
		border-radius: 4px 4px 0 0

	.activity-title
		display: flex
		align-items: center
		gap: 10px
		margin: 0
		font-family: "Titillium Web", "Open Sans", system-ui, sans-serif
		font-size: 24px
		font-weight: 600
		letter-spacing: -0.3px
		line-height: 1.2
		color: #222222

		.mdi
			display: inline-flex
			align-items: center
			justify-content: center
			flex-shrink: 0
			width: 30px
			height: 30px
			border-radius: 3px
			background-color: #e8f1fb
			color: #2185d0
			font-size: 16px

	.activity-table-wrap
		width: 100%
		overflow-x: auto
		-webkit-overflow-scrolling: touch

	.activity-table
		width: 100%
		min-width: 520px
		margin-top: 10px
		border-collapse: collapse
		font-size: 13px

		th
			padding: 8px 12px
			border-bottom: 1px solid #e5e7eb
			text-align: left
			text-transform: uppercase
			font-size: 11px
			font-weight: 600
			color: #6c757d

		td
			padding: 12px
			border-bottom: 1px solid #f3f4f6
			vertical-align: middle
			color: #222222

		tr:last-child td
			border-bottom: none

		.activity-when
			white-space: nowrap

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
		color: #6c757d

		&.type-room, &.type-access
			background-color: #e8f1fb
			color: #2185d0
		&.type-settings
			background-color: #f5f3ff
			color: #7c3aed
		&.type-user
			background-color: #dcfce7
			color: #16a34a
		&.type-moderation
			background-color: #fef2f2
			color: #dc2626
		&.type-chat
			background-color: #fff7ed
			color: #ea580c

	.activity-ref
		color: #2185d0
		font-weight: 500
		text-decoration: none

		&:hover
			text-decoration: underline

	.activity-empty
		color: #6c757d

	.activity-view-all
		display: block
		margin-top: 16px
		padding: 10px 16px
		border-top: 1px solid #f0f2f4
		text-align: center
		font-size: 12.5px
		font-weight: 500
		color: #2185d0
		text-decoration: none

		&:hover
			text-decoration: underline
</style>
