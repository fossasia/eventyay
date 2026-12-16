<template lang="pug">
.c-admin-announcements
	.ui-page-header
		h1 {{ $t('Announcements') }}
		organiser-module-nav
		.actions
			bunt-link-button#btn-create(:to="{name: 'admin:announcements:item', params: {announcementId: 'new'}}") {{ $t('Create a new announcement') }}
	.error(v-if="loadError")
		span {{ $t('Failed to load announcements.') }}
		bunt-button(@click="reloadAnnouncements") {{ $t('Retry') }}
	.page-content(v-else-if="announcements")
		.announcements-list
			.header
				.state {{ $t('state') }}
				.text {{ $t('text') }}
				.show-until {{ $t('show until') }}
			.tbody(v-scrollbar.y="")
				router-link.announcement.table-row(v-for="announcement of announcements", :to="{name: 'admin:announcements:item', params: {announcementId: announcement.id}}")
					.state(:class="[announcement.state, {expired: announcement.expired}]")
					.text {{ announcement.text }}
					.show-until {{ announcement.show_until ? announcement.show_until.format('LLL') : '' }}
		router-view(:announcements="rawAnnouncements")
</template>
<script>
// TODO
// - server won't send draft announcements via websocket?
// - add created column?
import { mapState } from 'vuex'
import moment from 'moment'
import api from 'lib/api'
import OrganiserModuleNav from 'components/OrganiserModuleNav'

export default {
	components: { OrganiserModuleNav },
	data() {
		return {
			rawAnnouncements: null,
			loadError: false,
			_unwatchConnected: null,
			_isUnmounted: false
		}
	},
	computed: {
		...mapState(['now', 'connected']),
		announcements() {
			if (!this.rawAnnouncements) return null
			return this.rawAnnouncements.map(announcement => {
				// COPYPASTA from store
				const showUntil = announcement.show_until ? moment(announcement.show_until) : null
				return Object.assign({}, announcement, {
					show_until: showUntil,
					expired: showUntil?.isBefore(this.now)
				})
			}).sort((a, b) => {
				if (a.state === 'draft' && b.state === 'active') return -1
				if (a.state === 'active' && b.state === 'draft') return 1
				if (a.state === 'draft' && b.state === 'archived') return -1
				if (a.state === 'archived' && b.state === 'draft') return 1
				if (a.state === 'active' && b.state === 'archived') return -1
				if (a.state === 'archived' && b.state === 'active') return 1
				if (a.state === 'active' && b.state === 'active') {
					if (a.expired && !b.expired) return 1
					if (!a.expired && b.expired) return -1
				}
				return a.show_until?.isAfter(b.show_until) ? -1 : 1
			})
		}
	},
	async created() {
		await this.reloadAnnouncements()
		if (!this.rawAnnouncements && !this.loadError) {
			this.watchConnectedForLoad()
		}
	},
	beforeUnmount() {
		this._isUnmounted = true
		this.clearConnectedWatcher()
	},
	methods: {
		clearConnectedWatcher() {
			if (!this._unwatchConnected) return
			this._unwatchConnected()
			this._unwatchConnected = null
		},
		watchConnectedForLoad() {
			if (this._unwatchConnected || this._isUnmounted) return
			this._unwatchConnected = this.$store.watch(
				state => state.connected,
				(connected) => {
					if (connected && !this.rawAnnouncements && !this.loadError) {
						this.reloadAnnouncements()
					}
				}
			)
		},
		async reloadAnnouncements() {
			if (this._isUnmounted) return
			this.loadError = false
			try {
				this.rawAnnouncements = await api.call('announcement.list')
				this.clearConnectedWatcher()
			} catch (error) {
				if (this._isUnmounted) return
				console.error('Failed to load announcements', error)
				this.loadError = true
			}
		}
	}
}
</script>
<style lang="stylus">
@import 'flex-table'

.c-admin-announcements
	display: flex
	flex-direction: column
	min-height: 0
	min-width: 0
	height: 100%
	#btn-create
		themed-button-primary()
	h2
		margin: 16px
	.page-content
		flex: auto
		display: flex
		min-height: 0
		min-width: 0
		.announcements-list
			flex-table()
			min-height: 0
			min-width: 0
			.announcement
				display: flex
				align-items: center
				color: $clr-primary-text-light
				cursor: pointer
				&.router-link-exact-active
					background-color: $clr-grey-200
			.state
				flex: none
				width: 80px
				padding: 0 4px 0 16px
				text-align: center
				+below('m')
					width: 64px
					padding: 0 4px 0 8px
			.text
				flex: auto
				min-width: 0
				ellipsis()
			.show-until
				flex: none
				width: 160px
				+below('m')
					display: none
			.announcement
				.active
					color: $clr-danger
					&.is-active
						color: $clr-success
			.tbody
				.state
					display: flex
					align-items: center
					justify-content: center
					&::before
						height: 18px
						padding: 2px 8px
						display: inline-block
						text-transform: uppercase
						font-weight: 500
						line-height: @height
						color: $clr-primary-text-dark
					&.draft::before
						content: 'draft'
						background-color: $clr-blue
					&.active::before
						content: 'active'
						background-color: $clr-success
					&.active.expired::before
						content: 'expired'
						background-color: $clr-warning
					&.archived::before
						content: 'archived'
						background-color: $clr-grey-600
</style>
