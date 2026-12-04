<template lang="pug">
.c-auditlog
	.ui-page-header
		h1 {{ $t('Logs') }}
		organiser-module-nav
		.actions
			.search-bar
				bunt-progress-circular.search-spinner(v-if="loading", size="18", role="status", :aria-label="$t('Loading')")
				i.mdi.mdi-magnify.search-icon(v-else)
				input.search-input(
					type="text",
					name="search",
					:placeholder="$t('Search log')",
					v-model="search",
					autocomplete="off",
					:aria-label="$t('Search log')"
				)
				.scope-toggle
					button.btn-scope(
						type="button",
						:class="{active: searchScope === 'all'}",
						:aria-pressed="searchScope === 'all'",
						:title="$t('Search across all records on the server')",
						@click="setSearchScope('all')"
					) {{ $t('All records') }}
					button.btn-scope(
						type="button",
						:class="{active: searchScope === 'page'}",
						:aria-pressed="searchScope === 'page'",
						:title="$t('Filter only records on current page')",
						@click="setSearchScope('page')"
					) {{ $t('Current page') }}
			organiser-module-nav
	.auditlog-list
		.header
			button.timestamp.sortable(
				type="button",
				@click="toggleSort",
				:title="$t('Sort by timestamp')",
				:aria-label="order === 'desc' ? $t('Sort ascending') : $t('Sort descending')"
			)
				span {{ $t('Timestamp') }}
				span.sort-indicator {{ order === 'desc' ? '▼' : '▲' }}
			.user {{ $t('User') }}
			.type {{ $t('Action type') }}
			.data {{ $t('Data') }}
		bunt-progress-circular.main-loading(v-if="entries === null", size="huge", :page="true", role="status", :aria-label="$t('Loading')")
		.empty-state.error-state(v-else-if="error")
			p {{ $t('Failed to load audit logs') }}
			bunt-button.btn-retry(@click="fetchEntries") {{ $t('Retry') }}
		.empty-state(v-else-if="displayedEntries.length === 0")
			p {{ $t('No audit logs found') }}
		RecycleScroller.tbody.bunt-scrollbar(
			v-else,
			:items="displayedEntries",
			:item-size="38",
			key-field="id",
			v-scrollbar.y=""
		)
			template(#default="{item: entry}")
				div.logentry.table-row(
					:key="entry.id",
					tabindex="0",
					role="button",
					:aria-label="`Log entry ${entry.type}`",
					@click.prevent="detailsPrompt = entry",
					@keydown.enter.self.prevent="detailsPrompt = entry",
					@keydown.space.self.prevent="detailsPrompt = entry"
				)
					.timestamp {{ moment(entry.timestamp).format('L LT') }}
					.user
						template(v-if="entry.user")
							avatar.avatar(v-if="entry.user.profile && (entry.user.profile.display_name || entry.user.profile.avatar)", :user="entry.user", :size="22")
							.name {{ entry.user.profile?.display_name || entry.user.id }}
						.name.empty-user(v-else) –
					.type(:title="entry.type") {{ entry.type }}
					.data(:title="formatData(entry.data)") {{ formatData(entry.data) }}
	.pagination-bar(v-if="entries !== null && !error")
		nav.pagination-container
			ul.pagination
				li(v-if="totalPages > 1 && currentPage > 1")
					button.page-link(
						type="button",
						:disabled="loading",
						@click="goToPage(currentPage - 1)",
						:aria-label="$t('Previous page')"
					)
						span «
				li.page-current
					span.page-link
						template(v-if="searchScope === 'page' && search.trim()") {{ displayedEntries.length }} {{ $t('matches on this page') }} ({{ totalRecords }} {{ $t('total') }})
						template(v-else-if="totalRecords > 0") {{ $t('Page') }} {{ currentPage }} {{ $t('of') }} {{ totalPages }} ({{ totalRecords }} {{ $t('elements') }})
						template(v-else) 0 {{ $t('elements') }}
				li(v-if="totalPages > 1 && currentPage < totalPages")
					button.page-link(
						type="button",
						:disabled="loading",
						@click="goToPage(currentPage + 1)",
						:aria-label="$t('Next page')"
					)
						span »
			.clearfix.page-size-links
				small {{ $t('Show per page:') }}
				template(v-for="(size, index) in [25, 50, 100]", :key="size")
					span.page-size-sep(v-if="index > 0") |
					button.page-size-link(
						type="button",
						:class="{active: pageSize === size}",
						@click="pageSize = size; onPageSizeChange()"
					)
						strong(v-if="pageSize === size") {{ size }}
						template(v-else) {{ size }}
	teleport(to="body")
		transition(name="prompt")
			prompt.details-prompt(v-if="detailsPrompt != null", @close="detailsPrompt = null")
				.content
					h2 {{ $t('Log Entry') }}
					.detail-meta
						.meta-item
							span.label {{ $t('Timestamp') }}:
							span.value {{ moment(detailsPrompt.timestamp).format('L LTS') }}
						.meta-item(v-if="detailsPrompt.user")
							span.label {{ $t('User') }}:
							span.value {{ detailsPrompt.user.profile?.display_name || detailsPrompt.user.id }}
						.meta-item
							span.label {{ $t('Action') }}:
							span.value.type-badge {{ detailsPrompt.type }}
					.detail-data
						span.label {{ $t('Data Payload') }}:
						pre {{ JSON.stringify(detailsPrompt.data, null, 2) }}
					.actions
						bunt-button#btn-close-details(@click="detailsPrompt = null") {{ $t('Close') }}
</template>
<script>
import api from 'lib/api'
import moment from 'moment'
import Avatar from 'components/Avatar'
import Prompt from 'components/Prompt'
import OrganiserModuleNav from 'components/OrganiserModuleNav'
import debounce from 'lodash/debounce'

export default {
	name: 'AuditLog',
	components: { Avatar, Prompt, OrganiserModuleNav },
	data() {
		return {
			moment,
			detailsPrompt: null,
			entries: null,
			search: '',
			searchScope: 'all',
			currentPage: 1,
			totalPages: 1,
			totalRecords: 0,
			pageSize: 50,
			order: 'desc',
			loading: false,
			error: false,
			debouncedSearch: null,
			currentRequestId: 0,
			lastFetchedSearch: ''
		}
	},
	computed: {
		displayedEntries() {
			if (!this.entries) return []
			if (this.searchScope === 'page' && this.search.trim()) {
				const q = this.search.trim().toLowerCase()
				return this.entries.filter(entry =>
					entry.user?.profile?.display_name?.toLowerCase()?.includes(q) ||
					String(entry.user?.id || '').toLowerCase().includes(q) ||
					entry.type?.toLowerCase()?.includes(q) ||
					JSON.stringify(entry.data)?.toLowerCase()?.includes(q)
				)
			}
			return this.entries
		},
		recordRangeStart() {
			if (this.totalRecords === 0) return 0
			return (this.currentPage - 1) * this.pageSize + 1
		},
		recordRangeEnd() {
			return Math.min(this.currentPage * this.pageSize, this.totalRecords)
		}
	},
	watch: {
		search() {
			if (this.searchScope === 'all') {
				this.debouncedSearch()
			}
		}
	},
	created() {
		this.debouncedSearch = debounce(() => {
			if (this.searchScope !== 'all') return
			this.currentPage = 1
			this.fetchEntries()
		}, 300)
		this.ensureConnectedAndFetch()
	},
	beforeUnmount() {
		this.currentRequestId++
		if (this.debouncedSearch) {
			this.debouncedSearch.cancel()
		}
		if (this._unwatchConnected) {
			this._unwatchConnected()
			this._unwatchConnected = null
		}
	},
	methods: {
		formatData(data) {
			if (!data) return ''
			if (typeof data === 'string') return data
			try {
				return JSON.stringify(data)
			} catch (e) {
				return String(data)
			}
		},
		setSearchScope(scope) {
			if (this.searchScope === scope) return
			this.searchScope = scope
			if (this.debouncedSearch) {
				this.debouncedSearch.cancel()
			}
			// Invalidate any in-flight request initiated under the old scope/search
			this.currentRequestId++
			const needsRefresh = Boolean(this.search.trim() || this.lastFetchedSearch || this.loading)
			if (needsRefresh) {
				this.currentPage = 1
				return this.fetchEntries()
			} else {
				this.loading = false
			}
		},
		toggleSort() {
			if (this.debouncedSearch) this.debouncedSearch.cancel()
			this.order = this.order === 'desc' ? 'asc' : 'desc'
			this.currentPage = 1
			this.fetchEntries()
		},
		onPageSizeChange() {
			if (this.debouncedSearch) this.debouncedSearch.cancel()
			this.currentPage = 1
			this.fetchEntries()
		},
		goToPage(page) {
			if (page < 1 || page > this.totalPages || page === this.currentPage) return
			if (this.debouncedSearch) this.debouncedSearch.cancel()
			this.currentPage = page
			this.fetchEntries()
		},
		ensureConnectedAndFetch() {
			if (this.$store.state.connected) {
				return this.fetchEntries()
			}
			this._unwatchConnected = this.$store.watch(
				state => state.connected,
				connected => {
					if (connected) {
						if (this._unwatchConnected) this._unwatchConnected()
						this._unwatchConnected = null
						this.fetchEntries()
					}
				}
			)
		},
		async fetchEntries() {
			const requestId = ++this.currentRequestId
			this.loading = true
			this.error = false
			try {
				const payload = {
					page: this.currentPage,
					page_size: this.pageSize,
					order: this.order
				}
				const activeSearch = (this.searchScope === 'all' && this.search.trim()) ? this.search.trim() : ''
				if (activeSearch) {
					payload.search = activeSearch
					payload.search_term = activeSearch
				}
				const res = await api.call('event.auditlog.list', payload)
				if (this.currentRequestId !== requestId) return

				const results = res?.results || []
				this.entries = results
				this.error = false
				this.lastFetchedSearch = activeSearch
				this.totalRecords = Number(res?.total != null ? res.total : results.length)
				const calculatedPages = Math.max(1, Math.ceil((this.totalRecords || 0) / this.pageSize))
				this.totalPages = Number(res?.total_pages != null ? res.total_pages : calculatedPages)
				this.currentPage = Number(res?.page != null ? res.page : this.currentPage)
			} catch (e) {
				if (this.currentRequestId === requestId) {
					console.error('Failed to fetch audit log entries', e)
					this.entries = []
					this.lastFetchedSearch = ''
					this.totalRecords = 0
					this.totalPages = 1
					this.currentPage = 1
					this.error = true
				}
			} finally {
				if (this.currentRequestId === requestId) {
					this.loading = false
				}
			}
		}
	}
}
</script>
<style lang="stylus">
@import 'flex-table'

.c-auditlog
	flex: 1 1 0
	display: flex
	flex-direction: column
	min-height: 0
	max-height: 100%
	overflow: hidden
	background-color: $clr-white

	.ui-page-header
		h1
			font-size: 20px
			font-weight: 600
			color: #0f172a
			margin: 0
			flex: 0 0 auto

		.actions
			display: flex
			align-items: center
			margin-left: auto
			flex-wrap: nowrap
			gap: 8px

			.search-bar
				width: 420px
				max-width: 100%
				gap: 6px

				.scope-toggle
					display: inline-flex
					align-items: center
					background-color: #f1f5f9
					padding: 2px
					border-radius: 3px
					flex: none
					height: 28px
					box-sizing: border-box
					margin-left: 2px

					.btn-scope
						border: none
						background: transparent
						padding: 2px 8px
						font-size: 12px
						font-weight: 500
						color: #666666
						cursor: pointer
						border-radius: 2px
						transition: background-color 0.15s ease, color 0.15s ease
						white-space: nowrap
						line-height: 18px
						display: inline-flex
						align-items: center
						justify-content: center
						height: 100%

						&:hover:not(.active)
							color: #333333
							background-color: rgba(0, 0, 0, 0.04)

						&.active
							background: #ffffff
							color: var(--color-primary, #2185d0)
							font-weight: 600
							box-shadow: 0 1px 2px rgba(0, 0, 0, 0.08)

	@media (max-width: 560px)
		.ui-page-header
			height: auto
			min-height: 56px
			flex-wrap: wrap
			padding-top: 8px
			padding-bottom: 8px

			.actions
				flex: 1 1 100%
				min-width: 0
				margin-left: 0
				flex-wrap: wrap

				.search-bar
					width: 100%

	.auditlog-list
		flex-table()
		position: relative
		min-height: 0
		flex: 1 1 0
		// Keep page chrome fixed; only the tbody scrolls
		overflow-x: hidden
		overflow-y: hidden
		font-size: 12.5px

		> .header, .tbody .table-row
			height: 38px
			line-height: 38px
			width: 100%
			box-sizing: border-box

		> .header > *, .tbody .table-row > *
			padding: 0 10px
			box-sizing: border-box

		.header
			background-color: #ffffff
			border-bottom: 2px solid #e7e7e7
			font-weight: 700
			font-size: 14px
			color: #333333
			flex: none

		// height: 0 + flex-grow forces a definite viewport so RecycleScroller can scroll
		.tbody.vue-recycle-scroller,
		.tbody
			flex: 1 1 0
			min-height: 0
			height: 0
			width: 100%
			overflow-x: hidden !important
			overflow-y: auto !important
			scrollbar-width: thin
			scrollbar-color: #c1c1c1 transparent

			// Vertical scrollbar only — no horizontal bar under the list
			&::-webkit-scrollbar
				width: 8px
				height: 0
			&::-webkit-scrollbar:horizontal
				display: none
				height: 0
			&::-webkit-scrollbar-track
				background: transparent
			&::-webkit-scrollbar-thumb
				background: #c1c1c1
				border-radius: 4px
				&:hover
					background: #a8a8a8

			.vue-recycle-scroller__item-wrapper
				width: 100%
			.vue-recycle-scroller__item-view
				width: 100%
			.logentry.table-row
				width: 100%
				max-width: 100%
				box-sizing: border-box
				min-width: 0

		.logentry
			cursor: pointer
			transition: background-color 0.1s ease
			&:focus-visible
				outline: 2px solid $clr-primary
				outline-offset: -2px

		.timestamp
			width: 140px
			flex: 0 0 140px
			ellipsis()

			&.sortable
				cursor: pointer
				user-select: none
				display: flex
				align-items: center
				gap: 4px
				background: transparent
				border: none
				padding: 0 10px
				font-size: inherit
				font-family: inherit
				font-weight: inherit
				color: inherit
				text-align: left

				&:hover
					color: $clr-primary

				&:focus-visible
					outline: 2px solid $clr-primary
					outline-offset: -2px

				.sort-indicator
					font-size: 10px
					opacity: 0.8

		.user
			width: 170px
			flex: 0 0 170px
			display: flex
			align-items: center

			.avatar
				width: 22px
				height: 22px
				flex-shrink: 0
				margin: 0 6px 0 0

			.name
				flex: auto
				ellipsis()

				&.empty-user
					color: #94a3b8

		.type
			width: 190px
			flex: 0 0 190px
			ellipsis()
			font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace
			font-size: 12px
			color: #1e293b

		.data
			flex: 1 1 auto
			min-width: 0
			ellipsis()
			font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace
			font-size: 12px
			color: #475569

		.main-loading
			margin: 40px auto

		.empty-state
			display: flex
			flex-direction: column
			gap: 12px
			align-items: center
			justify-content: center
			padding: 48px 16px
			color: #64748b
			font-size: 14px

			&.error-state
				color: $clr-danger

				.btn-retry
					themed-button-secondary()

	.pagination-bar
		// Match Tickets Bootstrap `.pagination` / `.pagination-container`
		flex: none
		display: flex
		justify-content: center
		padding: 12px 44px 16px 44px
		background-color: transparent
		border-top: none
		+below('m')
			padding: 12px 15px 16px 15px

		.pagination-container
			display: flex
			flex-direction: column
			align-items: center
			text-align: center
			gap: 6px
			margin: 0 0 4px 0
			width: auto

		.pagination
			display: inline-flex
			align-items: stretch
			list-style: none
			margin: 0
			padding: 0
			border-radius: 4px
			font-size: 0

			> li
				display: inline-flex
				vertical-align: middle

				> .page-link,
				> button.page-link,
				> span.page-link
					display: inline-flex
					align-items: center
					justify-content: center
					box-sizing: border-box
					height: 32px
					min-height: 32px
					max-height: 32px
					padding: 0 12px
					margin: 0 0 0 -1px
					border: 1px solid #dddddd
					background-color: #ffffff
					color: #337ab7
					font-size: 14px
					font-weight: normal
					font-family: inherit
					line-height: 20px
					text-decoration: none
					cursor: pointer
					appearance: none
					border-radius: 0
					outline: none

					&:hover:not(:disabled)
						background-color: #eeeeee
						color: #23527c
						z-index: 2

					&:disabled
						color: #777777
						cursor: not-allowed
						background-color: #ffffff

				&:first-child > .page-link,
				&:first-child > button.page-link,
				&:first-child > span.page-link
					margin-left: 0
					border-top-left-radius: 4px
					border-bottom-left-radius: 4px

				&:last-child > .page-link,
				&:last-child > button.page-link,
				&:last-child > span.page-link
					border-top-right-radius: 4px
					border-bottom-right-radius: 4px

				&.page-current > .page-link,
				&.page-current > span.page-link
					background-color: #ffffff
					color: #777777
					cursor: default
					z-index: 1

		.page-size-links
			display: flex
			align-items: center
			justify-content: center
			flex-wrap: wrap
			gap: 4px
			font-size: 12px
			color: #555555
			line-height: 1.5
			clear: both

			small
				margin-right: 4px
				font-size: 12px
				color: #555555

			.page-size-sep
				color: #999999
				margin: 0 2px

			.page-size-link
				appearance: none
				border: none
				background: transparent
				padding: 0
				color: #337ab7
				font-size: 12px
				cursor: pointer
				text-decoration: none
				line-height: inherit

				&:hover
					color: #23527c
					text-decoration: underline

				&.active,
				&:has(strong)
					color: #333333
					cursor: default
					text-decoration: none
					pointer-events: none

				strong
					font-weight: 700
					color: #333333

.details-prompt
	.prompt-wrapper
		width: 640px !important
		max-width: min(640px, 94vw) !important
		max-height: calc(100vh - 48px) !important
		display: flex
		flex-direction: column
		border-radius: 8px
		overflow: hidden

	.content
		display: flex
		flex-direction: column
		padding: 24px 28px !important
		gap: 16px
		overflow-y: auto
		min-height: 0
		flex: 1 1 auto
		box-sizing: border-box

		h2
			margin: 0
			font-size: 18px
			font-weight: 600
			color: #1e293b

		.detail-meta
			display: flex
			flex-direction: column
			gap: 8px
			background-color: #f8fafc
			padding: 14px 16px
			border-radius: 6px
			border: 1px solid #e2e8f0
			flex-shrink: 0

			.meta-item
				display: flex
				align-items: center
				gap: 10px
				font-size: 13.5px

				.label
					font-weight: 600
					color: #64748b
					min-width: 90px

				.value
					color: #1e293b
					word-break: break-all

				.type-badge
					background-color: #e0f2fe
					color: #0369a1
					padding: 2px 8px
					border-radius: 4px
					font-family: monospace
					font-size: 12px
					font-weight: 600

		.detail-data
			display: flex
			flex-direction: column
			gap: 8px
			min-height: 0
			flex: 1 1 auto

			.label
				font-weight: 600
				font-size: 13.5px
				color: #64748b

			pre
				margin: 0
				padding: 14px
				background-color: #f8fafc
				color: #0f172a
				border: 1px solid #e2e8f0
				border-radius: 6px
				font-size: 12.5px
				line-height: 1.5
				max-height: 300px
				overflow-y: auto
				overflow-x: auto
				box-sizing: border-box
				word-break: normal
				white-space: pre

		.actions
			display: flex
			justify-content: flex-end
			margin-top: 8px
			flex-shrink: 0

			#btn-close-details
				min-width: 90px
</style>
