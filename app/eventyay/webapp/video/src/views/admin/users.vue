<template lang="pug">
.c-admin-users(:class="{'is-mobile-cards': isMobileCards}")
	.ui-page-header
		h2 {{ $t('Users') }}
		organiser-module-nav
		.header-filters
			bunt-input.search(name="search", :placeholder="$t('Search users')", icon="search", v-model="search")

	.users-list(v-if="users && !isMobileCards")
		.header
			.avatar
			.id {{ $t('ID') }}
			.tokenid {{ $t('External ID') }}
			.name {{ $t('Name') }}
			.email {{ $t('Email') }}
			.ticket-info
				span.ticket-info-head-order {{ $t('Order/') }}
				span.ticket-info-head-ticket {{ $t('Ticket code') }}
			.wikimedia {{ $t('Wikimedia') }}
			.state {{ $t('State') }}
		RecycleScroller.tbody.bunt-scrollbar(v-if="users", :items="users", :item-size="56", v-scrollbar.y="")
			template(#default="{item: user}")
				.user.table-row(
					:class="{error: user.error, updating: user.updating}",
					tabindex="0",
					role="link",
					:aria-label="userRowAriaLabel(user)",
					@click="goToUser(user)",
					@keydown.enter.self.prevent="goToUser(user)"
				)
					avatar.avatar(:user="user", :size="24")
					.id(:title="user.id") {{ user.id }}
					.tokenid(:title="user.token_id || ''") {{ user.token_id || '–' }}
					.name(:title="userIdentityTitle(user)")
						| {{ user.profile.display_name }}
						.ui-badge(v-for="badge in user.badges") {{ badge }}
					.email(:title="user.email || ''") {{ user.email || '–' }}
					.ticket-info(@click.stop="")
						template(v-if="user.order_code && eventRouting.organizer && eventRouting.event")
							a.order-link(
								:href="orderHref(user)",
								target="_blank",
								rel="noopener noreferrer",
								:title="user.order_code",
								@click.stop
							) {{ user.order_code }}
							span.ticket-code(v-if="user.ticket_code", :title="user.ticket_code") {{ user.ticket_code }}
						span.ticket-code-only(v-else-if="user.ticket_code", :title="user.ticket_code") {{ user.ticket_code }}
						span.ticket-empty(v-else) –
					.wikimedia(:title="user.wikimedia_username || ''") {{ user.wikimedia_username || '–' }}
					.state {{ user.moderation_state || '–' }}
					.row-actions(v-if="user.id !== ownUser.id", @click.stop="")
						bunt-button.btn-open-dm(v-if="canMessage", @click="$store.dispatch('chat/openDirectMessage', {users: [user]})") message
						bunt-button.btn-ban(
							v-if="canManage && user.moderation_state !== 'banned'",
							:key="`${user.id}-ban`",
							@click="promptUserAction(user, 'ban')") {{ $t('ban') }}
						bunt-button.btn-silence(
							v-if="canManage && !user.moderation_state",
							:key="`${user.id}-silence`",
							@click="promptUserAction(user, 'silence')") {{ $t('silence') }}
						bunt-button.btn-reactivate(
							v-if="canManage && user.moderation_state",
							:key="`${user.id}-reactivate`",
							@click="promptUserAction(user, 'reactivate')") {{ user.moderation_state === 'banned' ? $t('unban') : $t('unsilence') }}
			template(#after)
				.load-more(v-if="!isLastPage")
					bunt-button(@click="loadUsers(page + 1)", :loading="loadingMore") {{ $t('Load more') }}

	.users-cards.bunt-scrollbar(v-else-if="users", v-scrollbar.y="")
		template(v-if="users")
			article.user-card(
				v-for="user in users",
				:key="user.id",
				:class="{error: user.error, updating: user.updating, [stateClass(user)]: true}",
				tabindex="0",
				role="link",
				:aria-label="userRowAriaLabel(user)",
				@click="goToUser(user)",
				@keydown.enter.self.prevent="goToUser(user)"
			)
				.user-card-top
					avatar.avatar(:user="user", :size="44")
					.user-card-identity
						.name
							| {{ user.profile.display_name }}
							.ui-badge(v-for="badge in user.badges") {{ badge }}
						.email {{ user.email || '–' }}
						.account-name(v-if="showsAccountName(user)") {{ user.account_name }}
					.state.state-pill(v-if="user.moderation_state", :class="stateClass(user)") {{ user.moderation_state }}
				.user-card-meta
					.meta-item
						span.meta-label {{ $t('ID') }}
						span.meta-value {{ user.id }}
					.meta-item
						span.meta-label {{ $t('External ID') }}
						span.meta-value {{ user.token_id || '–' }}
					.meta-item
						span.meta-label {{ $t('Wikimedia') }}
						span.meta-value {{ user.wikimedia_username || '–' }}
					.meta-item.meta-item-wide
						span.meta-label {{ $t('Order / Ticket') }}
						.meta-ticket(@click.stop="")
							template(v-if="user.order_code && eventRouting.organizer && eventRouting.event")
								a.order-link(
									:href="orderHref(user)",
									target="_blank",
									rel="noopener noreferrer",
									:title="user.order_code",
									@click.stop
								) {{ user.order_code }}
								span.ticket-code(v-if="user.ticket_code") {{ user.ticket_code }}
							span(v-else-if="user.ticket_code") {{ user.ticket_code }}
							span(v-else) –
				.user-card-actions(v-if="user.id !== ownUser.id", @click.stop="")
					bunt-button.btn-open-dm(v-if="canMessage", @click="$store.dispatch('chat/openDirectMessage', {users: [user]})") message
					bunt-button.btn-ban(
						v-if="canManage && user.moderation_state !== 'banned'",
						:key="`${user.id}-ban-m`",
						@click="promptUserAction(user, 'ban')") {{ $t('ban') }}
					bunt-button.btn-silence(
						v-if="canManage && !user.moderation_state",
						:key="`${user.id}-silence-m`",
						@click="promptUserAction(user, 'silence')") {{ $t('silence') }}
					bunt-button.btn-reactivate(
						v-if="canManage && user.moderation_state",
						:key="`${user.id}-reactivate-m`",
						@click="promptUserAction(user, 'reactivate')") {{ user.moderation_state === 'banned' ? $t('unban') : $t('unsilence') }}
			.load-more(v-if="!isLastPage")
				bunt-button(@click="loadUsers(page + 1)", :loading="loadingMore") {{ $t('Load more') }}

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
import Avatar from 'components/Avatar'
import UserActionPrompt from 'components/UserActionPrompt'
import OrganiserModuleNav from 'components/OrganiserModuleNav'
import debounce from 'lodash/debounce'

export default {
	name: 'AdminUsers',
	components: { Avatar, UserActionPrompt, OrganiserModuleNav },
	data() {
		return {
			users: null,
			_unwatchConnected: null,
			_isUnmounted: false,
			search: '',
			page: 1,
			isLastPage: false,
			loadingMore: false,
			debouncedSearch: null,
			currentSearchRequestId: 0,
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
		isMobileCards() {
			return Boolean(this.$mq?.below?.l)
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
		}
	},
	watch: {
		search() {
			this.debouncedSearch()
		}
	},
	async created() {
		this.debouncedSearch = debounce(this.doSearch, 300)
		await this.loadUsers(1)
		if (!this.users) {
			this.watchConnectedForLoad()
		}
	},
	beforeUnmount() {
		this._isUnmounted = true
		this.clearConnectedWatcher()
		if (this.debouncedSearch) {
			this.debouncedSearch.cancel()
		}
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
					if (connected && !this.users) {
						this.loadUsers(1)
					}
				}
			)
		},
		async doSearch() {
			await this.loadUsers(1)
		},
		async loadUsers(page) {
			if (this._isUnmounted) return
			if (page === 1) {
				this.users = null
			} else {
				this.loadingMore = true
			}
			const requestId = ++this.currentSearchRequestId
			try {
				const response = await api.call('user.list.search', {
					search_term: this.search.trim(),
					page: page,
					include_banned: true
				})
				if (this.currentSearchRequestId !== requestId) return
				const results = response.results.map(user => ({
					...user,
					updating: null,
					error: null
				}))
				if (page === 1) {
					this.users = results
				} else if (this.users) {
					this.users.push(...results)
				}
				this.isLastPage = response.isLastPage
				this.page = page
				if (page === 1) {
					this.clearConnectedWatcher()
				}
			} catch (e) {
				if (this.currentSearchRequestId === requestId) {
					console.error(e)
				}
			} finally {
				if (this.currentSearchRequestId === requestId) {
					this.loadingMore = false
				}
			}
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
		stateClass(user) {
			const state = user?.moderation_state
			if (state === 'banned') return 'is-banned'
			if (state === 'silenced') return 'is-silenced'
			return 'is-clear'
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
				if (updatedUser) {
					user.moderation_state = updatedUser.moderation_state
				}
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

	.users-list
		flex-table()
		font-size: 12px
		overflow-x: auto
		overflow-y: hidden
		-webkit-overflow-scrolling: touch
		> .header, .tbody .user.table-row
			width: 100%
			min-width: 980px
			max-width: none
			box-sizing: border-box
		.tbody.vue-recycle-scroller,
		.tbody
			min-width: 980px
		> .header > *, .tbody .user.table-row > *
			padding: 3px 6px
			box-sizing: border-box
		.avatar, .id, .tokenid, .wikimedia, .state
			flex-shrink: 0
		.id, .tokenid, .wikimedia, .state, .name, .email
			overflow: hidden
			text-overflow: ellipsis
			white-space: nowrap
		> .header > *
			line-height: 1.2
			white-space: normal
			overflow: hidden
			text-overflow: ellipsis
		.header, .user.table-row
			height: auto
			min-height: 56px
			line-height: 1.2
			align-items: stretch
			> .ticket-info
				line-height: 1.15
				padding-top: 2px
				padding-bottom: 2px
				justify-content: center
				white-space: normal
				overflow: hidden
				text-overflow: clip
		.tbody .table-row
			overflow: visible
			position: relative
		.user.table-row
			display: flex
			align-items: stretch
			color: $clr-primary-text-light
			cursor: pointer
			&:focus-visible
				outline: 2px solid $clr-primary
				outline-offset: 2px
			> *:not(.ticket-info)
				align-self: center
		.header
			> *:not(.ticket-info)
				align-self: center
		.avatar
			display: flex
			flex: 0 0 40px
			width: 40px
			min-width: 40px
			padding-left: 4px
			padding-right: 4px
			align-items: center
			justify-content: flex-start
			box-sizing: border-box
		.id
			flex: 0 0 56px
			width: 56px
			min-width: 56px
			max-width: 56px
		.tokenid
			flex: 0 0 108px
			width: 108px
			min-width: 108px
			max-width: 108px
		.name
			flex: 0.6 1 0
			min-width: 120px
			width: 0
			max-width: 150px
		.email
			flex: 0.75 1 0
			min-width: 140px
			width: 0
			max-width: 200px
		.ticket-info
			flex: 0.75 1 0
			min-width: 140px
			width: 0
			max-width: 240px
			flex-shrink: 1
			overflow: hidden
			display: flex
			flex-direction: column
			align-items: flex-start
			justify-content: center
			gap: 1px
			box-sizing: border-box
			.ticket-info-head-order, .ticket-info-head-ticket
				display: block
				font-weight: 600
				color: $clr-primary-text
				font-size: 9px
				line-height: 1.1
				text-transform: uppercase
				letter-spacing: 0.02em
			.order-link
				flex: 0 1 auto
				min-width: 0
				max-width: 100%
				color: $clr-primary
				text-decoration: none
				font-size: 11px
				overflow: hidden
				text-overflow: ellipsis
				white-space: nowrap
				&:hover
					text-decoration: underline
			.ticket-code, .ticket-code-only
				color: $clr-secondary-text-light
				font-size: 10px
				font-family: ui-monospace, monospace
				max-width: 100%
				overflow: hidden
				text-overflow: ellipsis
				white-space: nowrap
			.ticket-empty
				color: $clr-secondary-text-light
		.wikimedia
			flex: 0 0 160px
			width: 160px
			min-width: 160px
			max-width: 160px
		.state
			flex: 0 0 88px
			width: 88px
			min-width: 88px
			max-width: 88px
		.row-actions
			display: none
			position: absolute
			right: 0
			top: 50%
			transform: translateY(-50%)
			align-items: center
			gap: 2px
			padding: 0 8px
			z-index: 1
			.btn-open-dm
				button-style(style: clear)
			.btn-reactivate
				button-style(style: clear, color: $clr-success, text-color: $clr-success)
			.btn-ban
				button-style(style: clear, color: $clr-danger, text-color: $clr-danger)
			.btn-silence
				button-style(style: clear, color: $clr-deep-orange, text-color: $clr-deep-orange)
		.user.table-row:hover .row-actions,
		.user.table-row:focus-within .row-actions
			display: flex
		.load-more
			padding: 12px
			text-align: center

	.users-cards
		flex: auto
		min-height: 0
		min-width: 0
		width: 100%
		box-sizing: border-box
		overflow-x: hidden
		overflow-y: auto
		-webkit-overflow-scrolling: touch
		padding: 8px 16px 24px
		background-color: $clr-white

		.user-card
			display: flex
			flex-direction: column
			gap: 14px
			width: 100%
			box-sizing: border-box
			margin: 0 0 16px
			padding: 16px
			border: 1px solid #e7e7e7
			border-radius: 4px
			background-color: #ffffff
			box-shadow: 0 1px 2px rgba(0, 0, 0, 0.03)
			color: $clr-primary-text-light
			cursor: pointer
			&:last-of-type
				margin-bottom: 8px
			&:focus-visible
				outline: 2px solid $clr-primary
				outline-offset: 2px

		.user-card-top
			display: flex
			align-items: flex-start
			gap: 12px
			min-width: 0
			.avatar
				flex: none
			.user-card-identity
				flex: 1 1 auto
				min-width: 0
				display: flex
				flex-direction: column
				gap: 4px
				padding-top: 2px
			.name
				font-size: 16px
				font-weight: 600
				line-height: 1.3
				color: #0f172a
				overflow: hidden
				text-overflow: ellipsis
				.ui-badge
					margin-left: 6px
					vertical-align: middle
			.email, .account-name
				font-size: 13px
				line-height: 1.35
				color: #64748b
				overflow: hidden
				text-overflow: ellipsis
				white-space: nowrap
			.state-pill
				flex: none
				align-self: flex-start
				margin-top: 2px
				padding: 3px 8px
				border-radius: 4px
				font-size: 11px
				font-weight: 600
				line-height: 1.2
				text-transform: capitalize
				&.is-banned
					background-color: #fee2e2
					color: #b91c1c
				&.is-silenced
					background-color: #ffedd5
					color: #c2410c

		.user-card-meta
			display: grid
			grid-template-columns: repeat(2, minmax(0, 1fr))
			column-gap: 16px
			row-gap: 14px
			padding-top: 14px
			border-top: 1px solid #e7e7e7
			.meta-item
				display: flex
				flex-direction: column
				gap: 6px
				min-width: 0
			.meta-item-wide
				grid-column: 1 / -1
			.meta-label
				font-size: 11px
				font-weight: 600
				letter-spacing: 0.04em
				text-transform: uppercase
				color: #94a3b8
				line-height: 1.2
			.meta-value
				font-size: 13px
				line-height: 1.35
				color: #334155
				overflow: hidden
				text-overflow: ellipsis
				white-space: nowrap
			.meta-item:nth-child(1) .meta-value,
			.meta-item:nth-child(2) .meta-value
				font-family: ui-monospace, SFMono-Regular, Menlo, monospace
			.meta-ticket
				display: flex
				flex-direction: column
				gap: 4px
				min-width: 0
				font-size: 13px
				color: #334155
			.order-link
				color: $clr-primary
				text-decoration: none
				overflow: hidden
				text-overflow: ellipsis
				white-space: nowrap
				&:hover
					text-decoration: underline
			.ticket-code
				color: #64748b
				font-family: ui-monospace, SFMono-Regular, Menlo, monospace
				font-size: 12px

		.user-card-actions
			display: flex
			flex-wrap: wrap
			align-items: center
			gap: 8px
			padding-top: 14px
			border-top: 1px solid #e7e7e7
			.btn-open-dm
				button-style(style: clear)
				border: 1px solid #cccccc
				color: #333333
				background-color: #ffffff
				&:hover
					background-color: #e6e6e6
			.btn-reactivate
				button-style(color: $clr-success)
			.btn-ban
				button-style(color: $clr-danger)
			.btn-silence
				button-style(color: $clr-deep-orange)
			.bunt-button
				min-width: 0
				min-height: 34px
				height: 34px
				padding: 0 12px
				font-size: 14px
				font-weight: 500
				border-radius: 4px
				text-transform: capitalize
				box-sizing: border-box

		.load-more
			padding: 8px 0 4px
			text-align: center
</style>

