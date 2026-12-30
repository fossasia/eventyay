<template lang="pug">
.c-admin-users
	.ui-page-header
		h2 {{ $t('Users') }}
		organiser-module-nav
		.header-filters
			bunt-input.search(name="search", :placeholder="$t('Search users')", icon="search", v-model="search")
			.filter-actions
				button.btn-filter(
					v-if="activeFilterCount > 0",
					type="button",
					:title="$t('Reset all filters')",
					:aria-label="$t('Reset all filters')",
					@click="clearFilters"
				)
					i.fa.fa-eraser(aria-hidden="true")
				button.btn-filter(
					ref="filterToggle",
					type="button",
					aria-controls="users-filter-panel",
					:aria-expanded="showFilters",
					@click="showFilters = !showFilters"
				)
					i.fa.fa-sliders(aria-hidden="true")
					| {{ $t('Filters') }}
					span.filter-count(v-if="activeFilterCount > 0") {{ activeFilterCount }}

	#users-filter-panel.filter-panel(v-show="showFilters", role="group", :aria-label="$t('Filters')")
		label.filter-field(v-if="tracksActivity")
			span {{ $t('Activity status') }}
			select(v-model="activity", name="activity", @change="loadFirstPage")
				option(value="") {{ $t('All') }}
				option(value="active") {{ $t('Currently active') }}
				option(value="inactive") {{ $t('Inactive') }}
		label.filter-field
			span {{ $t('Last active from') }}
			input(v-model="lastActiveFrom", name="last_active_from", type="date", :max="lastActiveTo || '9999-12-31'", @input="reloadAfterTyping")
		label.filter-field
			span {{ $t('Last active to') }}
			input(v-model="lastActiveTo", name="last_active_to", type="date", :min="lastActiveFrom", max="9999-12-31", @input="reloadAfterTyping")
		label.filter-field
			span {{ $t('Moderation state') }}
			select(v-model="moderationState", name="moderation_state", @change="loadFirstPage")
				option(value="") {{ $t('All') }}
				option(value="normal") {{ $t('Normal') }}
				option(value="silenced") {{ $t('Silenced') }}
				option(v-if="canManage", value="banned") {{ $t('Banned') }}
		label.filter-field
			span {{ $t('Ticket status') }}
			select(v-model="ticketStatus", name="ticket", @change="loadFirstPage")
				option(value="") {{ $t('All') }}
				option(value="with") {{ $t('With ticket') }}
				option(value="without") {{ $t('Without ticket') }}
		label.filter-field
			span {{ $t('Organization') }}
			input(v-model="organization", name="organization", type="text", autocomplete="off", @input="reloadAfterTyping")

	.users-list
		.header
			div(v-for="column of columns", :key="column.key", :class="column.key")
				span.column-label {{ column.label }}
				.sort-links(v-if="column.sortable")
					button.sort-link(
						v-for="direction of ['desc', 'asc']",
						:key="direction",
						type="button",
						:class="{'sort-active': orderBy === column.key && order === direction}",
						:aria-pressed="orderBy === column.key && order === direction",
						:title="sortLabel(column, direction)",
						:aria-label="sortLabel(column, direction)",
						@click="sortBy(column.key, direction)"
					)
						i.fa(:class="direction === 'desc' ? 'fa-caret-down' : 'fa-caret-up'", aria-hidden="true")
		bunt-progress-circular.main-loading(v-if="users === null && !error", size="huge", :page="true")
		.empty-state.error-state(v-else-if="error")
			p {{ $t('Failed to load users') }}
			bunt-button.btn-retry(:loading="loading", @click="loadUsers") {{ $t('Retry') }}
		.empty-state(v-else-if="users.length === 0")
			p {{ search.trim() || activeFilterCount > 0 ? $t('No users match your search or filters') : $t('No users yet') }}
		RecycleScroller.tbody.bunt-scrollbar(v-else, ref="scroller", :class="{'is-loading': loading}", :items="users", :item-size="48", v-scrollbar.y="")
			template(#default="{item: user}")
				.user.table-row(
					tabindex="0",
					role="link",
					:aria-label="userRowAriaLabel(user)",
					@click="goToUser(user)",
					@keydown.enter.self.prevent="goToUser(user)"
				)
					.id(:title="user.id") {{ user.id }}
					.name(:title="userIdentityTitle(user)")
						avatar.avatar(:user="user", :size="24")
						.identity
							.display-name {{ user.profile.display_name || '–' }}
							.account-name(v-if="showsAccountName(user)") {{ user.account_name }}
						.ui-badge(v-for="badge in user.badges", :key="badge") {{ badge }}
					.organization(:title="user.organization || ''") {{ user.organization || '–' }}
					.email(:title="user.email || ''") {{ user.email || '–' }}
					.currently_active
						span.activity(v-if="typeof user.is_online === 'boolean'", :class="{'is-active': user.is_online}") {{ user.is_online ? $t('Active') : $t('Inactive') }}
						template(v-else) –
					.last_active {{ user.last_login ? moment(user.last_login).format('L LT') : '–' }}
					.ticket
						template(v-if="user.order_code && eventRouting.organizer && eventRouting.event")
							a.order-link(
								:href="orderHref(user)",
								target="_blank",
								rel="noopener noreferrer",
								:title="user.order_code",
								@click.stop
							) {{ user.order_code }}
							span.ticket-code(v-if="user.ticket_code", :title="user.ticket_code") {{ user.ticket_code }}
						span.ticket-code(v-else-if="user.ticket_code", :title="user.ticket_code") {{ user.ticket_code }}
						template(v-else) –
					.moderation_state
						span.state-pill(:class="`is-${user.moderation_state || 'normal'}`") {{ moderationLabel(user) }}
					.actions(@click.stop="")
						template(v-if="user.id !== ownUser.id")
							button.btn-action(
								v-if="canMessage",
								type="button",
								:title="$t('Message')",
								:aria-label="$t('Message')",
								@click="$store.dispatch('chat/openDirectMessage', {users: [user]})"
							)
								i.mdi.mdi-message-text-outline(aria-hidden="true")
							template(v-if="canManage")
								button.btn-action.is-danger(
									v-if="user.moderation_state !== 'banned'",
									type="button",
									:title="$t('Ban')",
									:aria-label="$t('Ban')",
									@click="promptUserAction(user, 'ban')"
								)
									i.mdi.mdi-account-cancel(aria-hidden="true")
								button.btn-action.is-warning(
									v-if="!user.moderation_state",
									type="button",
									:title="$t('Silence')",
									:aria-label="$t('Silence')",
									@click="promptUserAction(user, 'silence')"
								)
									i.mdi.mdi-volume-off(aria-hidden="true")
								button.btn-action.is-success(
									v-else,
									type="button",
									:title="reactivateLabel(user)",
									:aria-label="reactivateLabel(user)",
									@click="promptUserAction(user, 'reactivate')"
								)
									i.mdi.mdi-account-check(aria-hidden="true")
						button.btn-action(
							type="button",
							:title="$t('View details')",
							:aria-label="$t('View details')",
							@click="goToUser(user)"
						)
							i.mdi.mdi-eye-outline(aria-hidden="true")

	pagination-bar(
		v-if="users !== null && !error",
		:page="page",
		:total-pages="totalPages",
		:total="total",
		:page-size="pageSize",
		:loading="loading",
		@update:page="goToPage",
		@update:page-size="setPageSize"
	)

	transition(name="prompt")
		user-action-prompt(
			v-if="userAction && selectedUser",
			:action="userAction",
			:user="selectedUser",
			:closeDelay="0",
			@close="completedUserAction"
		)
</template>
<script>
import { mapState, mapGetters } from 'vuex'
import api from 'lib/api'
import moment from 'moment'
import Avatar from 'components/Avatar'
import UserActionPrompt from 'components/UserActionPrompt'
import OrganiserModuleNav from 'components/OrganiserModuleNav'
import PaginationBar from 'components/PaginationBar'
import debounce from 'lodash/debounce'

const ACTIVITY_REFRESH_INTERVAL = 20000

const noFilters = {
	activity: '',
	lastActiveFrom: '',
	lastActiveTo: '',
	moderationState: '',
	ticketStatus: '',
	organization: ''
}

// Survives leaving the page, so coming back from a user's details restores the same view.
const savedView = {
	search: '',
	...noFilters,
	showFilters: false,
	page: 1,
	pageSize: 25,
	orderBy: 'last_active',
	order: 'desc'
}

export default {
	name: 'AdminUsers',
	components: { Avatar, UserActionPrompt, OrganiserModuleNav, PaginationBar },
	data() {
		return {
			...savedView,
			moment,
			users: null,
			total: 0,
			totalPages: 1,
			loading: false,
			error: false,
			_unwatchConnected: null,
			_isUnmounted: false,
			debouncedSearch: null,
			currentSearchRequestId: 0,
			activityRefreshTimeout: null,
			selectedUser: null,
			userAction: null
		}
	},
	computed: {
		...mapState({
			ownUser: 'user',
			world: 'world',
			connected: 'connected',
		}),
		...mapGetters(['hasPermission', 'eventRouting']),
		columns() {
			return [
				{ key: 'id', label: this.$t('ID'), sortable: true },
				{ key: 'name', label: this.$t('Name'), sortable: true },
				{ key: 'organization', label: this.$t('Organization'), sortable: true },
				{ key: 'email', label: this.$t('Email'), sortable: true },
				{ key: 'currently_active', label: this.$t('Currently active'), sortable: this.tracksActivity },
				{ key: 'last_active', label: this.$t('Last active'), sortable: true },
				{ key: 'ticket', label: this.$t('Ticket code'), sortable: true },
				{ key: 'moderation_state', label: this.$t('Moderation state'), sortable: true },
				{ key: 'actions', label: this.$t('Actions') }
			]
		},
		liveFeatures() {
			return Object.assign({
				chat_rooms: false,
				kiosks: false,
				direct_messaging: false,
				announcements: false
			}, this.world?.live_features || window.eventyay?.liveFeatures || {})
		},
		canMessage() {
			return this.hasPermission('world:chat.direct') && this.liveFeatures.direct_messaging
		},
		canManage() {
			return this.hasPermission('world:users.manage')
		},
		activeFilterCount() {
			return [
				this.activity,
				this.lastActiveFrom || this.lastActiveTo,
				this.moderationState,
				this.ticketStatus,
				this.organization.trim()
			].filter(Boolean).length
		},
		tracksActivity() {
			// Who is connected comes from the event views, which events can turn off.
			return this.world?.track_event_views !== false
		}
	},
	watch: {
		search: 'reloadAfterTyping',
		tracksActivity() {
			// Tracking can be turned off while the page is open.
			if (this.dropActivityOptions()) this.loadFirstPage()
		}
	},
	async created() {
		this.debouncedSearch = debounce(this.loadFirstPage, 300)
		this.dropActivityOptions()
		await this.loadUsers()
		if (!this.users) {
			this.watchConnectedForLoad()
		}
		this.scheduleActivityRefresh()
	},
	beforeUnmount() {
		this._isUnmounted = true
		this.clearConnectedWatcher()
		window.clearTimeout(this.activityRefreshTimeout)
		this.debouncedSearch.cancel()
		this.currentSearchRequestId++
		for (const key of Object.keys(savedView)) {
			savedView[key] = this[key]
		}
	},
	methods: {
		dropActivityOptions() {
			// Sorting and filtering by Currently active are not offered without activity tracking.
			if (this.tracksActivity || (this.orderBy !== 'currently_active' && !this.activity)) return false
			this.activity = ''
			if (this.orderBy === 'currently_active') {
				this.orderBy = 'last_active'
				this.order = 'desc'
			}
			return true
		},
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
					if (connected && !this.users) {
						this.loadUsers()
					}
				}
			)
		},
		reloadAfterTyping() {
			// A response to the old search or filters must not bring back its page number.
			this.currentSearchRequestId++
			this.page = 1
			this.debouncedSearch()
		},
		async clearFilters() {
			Object.assign(this, noFilters)
			// The reset button goes away, so keyboard focus moves to the one next to it.
			this.$refs.filterToggle.focus()
			await this.loadFirstPage()
		},
		filterParams() {
			// Days start and end in the timezone the Last active column is shown in.
			return {
				activity: this.activity,
				last_active_from: this.lastActiveFrom && moment(this.lastActiveFrom).toISOString(),
				last_active_before: this.lastActiveTo && moment(this.lastActiveTo).add(1, 'day').toISOString(),
				moderation_state: this.moderationState,
				ticket: this.ticketStatus,
				organization: this.organization.trim()
			}
		},
		async loadFirstPage() {
			this.debouncedSearch.cancel()
			this.page = 1
			await this.loadUsers()
		},
		async loadUsers() {
			const requestId = ++this.currentSearchRequestId
			this.loading = true
			try {
				const response = await api.call('user.list.table', {
					search: this.search.trim(),
					page: this.page,
					page_size: this.pageSize,
					order_by: this.orderBy,
					order: this.order,
					filters: this.filterParams()
				})
				if (this.currentSearchRequestId !== requestId) return
				this.users = response.results
				this.total = response.total
				this.totalPages = response.total_pages
				this.page = response.page
				this.error = false
				this.$refs.scroller?.scrollToPosition(0)
			} catch (e) {
				if (this.currentSearchRequestId === requestId) {
					console.error('Failed to load users', e)
					this.error = true
				}
			} finally {
				if (this.currentSearchRequestId === requestId) {
					this.loading = false
				}
			}
		},
		scheduleActivityRefresh() {
			if (this._isUnmounted) return
			this.activityRefreshTimeout = window.setTimeout(this.refreshActivity, ACTIVITY_REFRESH_INTERVAL)
		},
		async refreshActivity() {
			// Updates the rows in place: reloading the page could move rows away from the organizer.
			const ids = (this.users || []).map(user => user.id)
			if (ids.length && this.connected) {
				const requestId = this.currentSearchRequestId
				try {
					const {results} = await api.call('user.list.table', {ids})
					// Rows loaded meanwhile already have newer values.
					const current = this.currentSearchRequestId === requestId
					for (const activity of current ? results : []) {
						const row = this.users?.find(user => user.id === activity.id)
						if (row) {
							row.last_login = activity.last_login
							row.is_online = activity.is_online
						}
					}
				} catch (e) {
					console.error('Failed to refresh user activity', e)
				}
			}
			this.scheduleActivityRefresh()
		},
		async goToPage(page) {
			this.debouncedSearch.cancel()
			this.page = page
			await this.loadUsers()
		},
		async setPageSize(pageSize) {
			this.pageSize = pageSize
			await this.loadFirstPage()
		},
		async sortBy(orderBy, order) {
			this.orderBy = orderBy
			this.order = order
			await this.loadFirstPage()
		},
		sortLabel(column, direction) {
			return direction === 'asc'
				? this.$t('Sort by {{column}}, ascending', {column: column.label})
				: this.$t('Sort by {{column}}, descending', {column: column.label})
		},
		moderationLabel(user) {
			switch (user.moderation_state) {
				case 'banned': return this.$t('Banned')
				case 'silenced': return this.$t('Silenced')
				default: return this.$t('Normal')
			}
		},
		reactivateLabel(user) {
			return user.moderation_state === 'banned' ? this.$t('Unban') : this.$t('Unsilence')
		},
		orderHref(user) {
			const {organizer, event} = this.eventRouting
			return `/control/event/${encodeURIComponent(organizer)}/${encodeURIComponent(event)}/orders/${encodeURIComponent(user.order_code)}/`
		},
		goToUser(user) {
			this.$router.push({ name: 'admin:user', params: { userId: user.id } })
		},
		userIdentityTitle(user) {
			const display = (user.profile?.display_name || '').trim()
			const account = (user.account_name || '').trim()
			if (account && account !== display) return `${display} (${account})`
			return display
		},
		showsAccountName(user) {
			const display = (user.profile?.display_name || '').trim()
			const account = (user.account_name || '').trim()
			return Boolean(account && account !== display)
		},
		userRowAriaLabel(user) {
			const name = this.userIdentityTitle(user)
			return name ? `User ${name}` : `User ${user.id}`
		},
		promptUserAction(user, action) {
			this.selectedUser = user
			this.userAction = action
		},
		async completedUserAction() {
			const user = this.selectedUser
			this.userAction = null
			this.selectedUser = null
			if (!user) return

			this._latestUserRefresh = this._latestUserRefresh || {}
			const refreshId = Date.now()
			this._latestUserRefresh[user.id] = refreshId

			try {
				const updatedUser = await api.call('user.fetch', {id: user.id})
				if (this._latestUserRefresh[user.id] !== refreshId) return
				// The list may have been reloaded while the prompt was open.
				const row = this.users?.find(u => u.id === user.id)
				if (updatedUser && row) {
					row.moderation_state = updatedUser.moderation_state
				}
				// A list requested before the action would bring back the old state.
				if (this.loading) await this.loadUsers()
			} catch (e) {
				console.error('Failed to refresh user moderation state:', e)
			}
		}
	}
}
</script>
<style lang="stylus">
@import 'flex-table'

.c-admin-users
	display: flex
	flex-direction: column
	flex: auto
	min-height: 0
	min-width: 0
	width: 100%
	box-sizing: border-box
	background-color: $clr-white
	+below('m')
		overflow-y: auto

	.filter-actions
		display: flex
		gap: 8px
		+below('m')
			order: 3
	.btn-filter
		appearance: none
		display: inline-flex
		align-items: center
		gap: 6px
		height: 34px
		padding: 0 12px
		border: 1px solid #cccccc
		border-radius: 4px
		background-color: #ffffff
		color: #333333
		font-size: 14px
		cursor: pointer
		&:hover
			background-color: #e6e6e6
		&:focus-visible
			outline: 2px solid $clr-primary
			outline-offset: 1px
	.filter-count
		min-width: 18px
		padding: 0 5px
		border-radius: 9px
		box-sizing: border-box
		background-color: #666666
		color: #ffffff
		font-size: 12px
		line-height: 18px
		text-align: center

	.filter-panel
		flex: none
		display: grid
		grid-template-columns: repeat(auto-fit, minmax(150px, 1fr))
		gap: 12px 16px
		margin: 0 44px 12px
		padding: 12px
		border: 1px solid #dddddd
		border-radius: 4px
		background-color: #fafafa
		+below('m')
			grid-template-columns: repeat(auto-fit, minmax(130px, 1fr))
			margin: 0 16px 12px
	.filter-field
		font-size: 13px
		> span
			display: block
			margin-bottom: 4px
			font-weight: 700
		input, select
			width: 100%
			height: 34px
			padding: 0 8px
			border: 1px solid #cccccc
			border-radius: 4px
			box-sizing: border-box
			background-color: #ffffff
			color: inherit
			font-family: inherit
			font-size: 14px
			&:focus-visible
				outline: 2px solid $clr-primary

	.users-list
		flex-table()
		// Keeps rows visible when the open filters fill a small screen.
		+below('m')
			flex: 1 0 280px
		font-size: 13px
		min-height: 0
		overflow-x: auto
		overflow-y: hidden
		-webkit-overflow-scrolling: touch
		> .header, .tbody
			width: 100%
			// The narrowest columns that keep every heading word in one piece.
			min-width: 932px
			+below('m')
				min-width: 1050px
		.tbody
			overflow-x: hidden
		> .header > *, .tbody .table-row > *
			flex: 1 1 0
			min-width: 0
			padding: 0 6px
			box-sizing: border-box
			ellipsis()
		> .header
			align-items: center
			height: auto
			min-height: 44px
			font-size: 13px
			line-height: 1.3
			> *
				display: flex
				align-items: center
				white-space: normal
			// A long label wraps, the sort arrows stay together next to it.
			.column-label
				min-width: 0
				overflow-wrap: anywhere
			.sort-links
				flex: none
				white-space: nowrap
		.tbody.is-loading
			opacity: 0.5
		.user.table-row
			font-size: 13px
			cursor: pointer
			&:focus-visible
				outline: 2px solid $clr-primary
				outline-offset: -2px

		.sort-link
			appearance: none
			border: none
			background: transparent
			padding: 0 2px
			margin-left: 2px
			font-size: inherit
			color: #777777
			cursor: pointer
			&:hover, &:focus, &.sort-active
				color: var(--color-primary, #2185d0)
			&:focus-visible
				outline: 2px solid var(--color-primary, #2185d0)
				outline-offset: 1px
				border-radius: 2px

		> .header > .id, .tbody .table-row > .id
			flex: 0 1 64px
			min-width: 58px
			padding-left: 8px
		> .header > .name, .tbody .table-row > .name
			min-width: 90px
		> .header > .name, .tbody .table-row > .name, > .header > .organization, .tbody .table-row > .organization
			flex-grow: 1.2
		> .header > .organization, .tbody .table-row > .organization
			min-width: 126px
		> .header > .email, .tbody .table-row > .email
			flex-grow: 1.4
			min-width: 78px
		> .header > .ticket, .tbody .table-row > .ticket
			min-width: 84px
		> .header > .currently_active, .tbody .table-row > .currently_active
			flex: 0 1 110px
			min-width: 104px
		> .header > .last_active, .tbody .table-row > .last_active
			flex: 0 0 136px
		> .header > .moderation_state, .tbody .table-row > .moderation_state
			flex: 0 1 156px
			min-width: 120px
		> .header > .actions, .tbody .table-row > .actions
			flex: 0 0 136px

		.tbody .name
			display: flex
			align-items: center
			gap: 8px
			.avatar
				flex: none
			.identity
				display: flex
				flex-direction: column
				min-width: 0
				line-height: 1.3
			.display-name, .account-name
				ellipsis()
			.account-name
				color: $clr-secondary-text-light
				font-size: 11px
			.ui-badge
				flex: none

		.tbody .ticket
			display: flex
			flex-direction: column
			justify-content: center
			line-height: 1.3
			.order-link
				color: $clr-primary
				ellipsis()
			.ticket-code
				color: $clr-secondary-text-light
				font-family: ui-monospace, monospace
				font-size: 11px
				ellipsis()

		.tbody .currently_active
			display: flex
			align-items: center
		.activity
			display: inline-flex
			align-items: center
			gap: 6px
			color: $clr-secondary-text-light
			&::before
				content: ''
				flex: none
				width: 8px
				height: 8px
				border-radius: 50%
				background-color: $clr-disabled-text-light
			&.is-active
				color: inherit
				&::before
					background-color: $clr-success

		.state-pill
			padding: 3px 8px
			border-radius: 4px
			font-size: 12px
			&.is-normal
				padding: 0
			&.is-banned
				background-color: #fee2e2
				color: #b91c1c
			&.is-silenced
				background-color: #ffedd5
				color: #c2410c

		.tbody .actions
			display: flex
			align-items: center
			gap: 4px
			cursor: default
		.btn-action
			appearance: none
			display: inline-flex
			align-items: center
			justify-content: center
			width: 28px
			height: 28px
			padding: 0
			border: 1px solid #cccccc
			border-radius: 4px
			background-color: #ffffff
			color: #333333
			font-size: 16px
			cursor: pointer
			&:hover
				background-color: #e6e6e6
			&:focus-visible
				outline: 2px solid $clr-primary
				outline-offset: 1px
			&.is-danger
				color: $clr-danger
			&.is-warning
				color: $clr-deep-orange
			&.is-success
				color: $clr-success

		.main-loading
			margin: 40px auto

		.empty-state
			display: flex
			flex-direction: column
			align-items: center
			gap: 12px
			padding: 48px 16px
			color: #64748b
			font-size: 14px
			&.error-state
				color: $clr-danger
				.btn-retry
					themed-button-secondary()
</style>
