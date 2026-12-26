<template lang="pug">
.c-auditlog
	.ui-page-header
		h1 {{ $t('Video activity') }}
		organiser-module-nav
		.header-filters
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
				.scope-toggle(role="group", :aria-label="$t('Search scope')")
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
	.auditlog-list
		audit-log-table(
			:entries="displayedEntries",
			:error="error",
			:room-names="activityRoomNames",
			:sortable="true",
			:order="order",
			:interactive="true",
			:scrollable="true",
			:empty-text="$t('No audit logs found')",
			:error-text="$t('Failed to load audit logs')",
			@toggle-sort="toggleSort",
			@retry="fetchEntries",
			@select="detailsPrompt = $event",
			@user-names="resolvedUserNames = $event",
			@kiosk-names="resolvedKioskNames = $event"
		)
	pagination-bar(
		v-if="entries !== null && !error",
		:page="currentPage",
		:total-pages="totalPages",
		:total="totalRecords",
		:page-size="pageSize",
		:loading="loading",
		@update:page="goToPage",
		@update:page-size="onPageSizeChange"
	)
		template(v-if="searchScope === 'page' && search.trim()", #summary) {{ displayedEntries.length }} {{ $t('matches on this page') }} ({{ totalRecords }} {{ $t('total') }})
	teleport(to="body")
		transition(name="prompt")
			prompt.details-prompt(v-if="detailsPrompt != null", @close="detailsPrompt = null")
				.content
					h2 {{ $t('Log Entry') }}
					.detail-meta
						.meta-item
							span.label {{ $t('Timestamp') }}:
							span.value {{ moment(detailsPrompt.timestamp).format('L LTS') }}
						.meta-item
							span.label {{ $t('User') }}:
							span.value {{ detailsUserLabel }}
						.meta-item
							span.label {{ $t('Action') }}:
							span.value.type-badge {{ detailsPrompt.type }}
						.meta-item(v-if="detailsSummary")
							span.label {{ $t('Message') }}:
							span.value {{ detailsSummary }}
					.detail-data
						span.label {{ $t('Data Payload') }}:
						pre {{ JSON.stringify(detailsPrompt.data, null, 2) }}
					.actions
						bunt-button#btn-close-details(@click="detailsPrompt = null") {{ $t('Close') }}
</template>
<script>
import { mapState } from 'vuex'
import api from 'lib/api'
import moment from 'lib/timetravelMoment'
import Prompt from 'components/Prompt'
import OrganiserModuleNav from 'components/OrganiserModuleNav'
import AuditLogTable from 'components/AuditLogTable'
import { auditEntryActor, auditUserLabel, buildRoomNamesMap, describeAuditEntry } from 'lib/audit-log-display'
import PaginationBar from 'components/PaginationBar'
import debounce from 'lodash/debounce'

export default {
	name: 'AuditLog',
	components: { Prompt, OrganiserModuleNav, AuditLogTable, PaginationBar },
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
			lastFetchedSearch: '',
			resolvedUserNames: {},
			resolvedKioskNames: {}
		}
	},
	computed: {
		...mapState(['connected', 'rooms']),
		activityRoomNames() {
			return buildRoomNamesMap(this.rooms, value => this.$localize(value))
		},
		detailsUserLabel() {
			if (!this.detailsPrompt) return ''
			const t = (key, params) => this.$t(key, params)
			return auditUserLabel(auditEntryActor(this.detailsPrompt), t)
		},
		detailsSummary() {
			if (!this.detailsPrompt) return ''
			const t = (key, params) => this.$t(key, params)
			return describeAuditEntry(this.detailsPrompt, {
				t,
				localize: value => this.$localize(value),
				roomNames: this.activityRoomNames,
				userNames: this.resolvedUserNames,
				kioskNames: this.resolvedKioskNames
			}).message
		},
		displayedEntries() {
			if (this.entries === null) return null
			if (this.searchScope === 'page' && this.search.trim()) {
				const q = this.search.trim().toLowerCase()
				const t = (key, params) => this.$t(key, params)
				return this.entries.filter(entry => {
					const actor = auditEntryActor(entry)
					const description = describeAuditEntry(entry, {
						t,
						localize: value => this.$localize(value),
						roomNames: this.activityRoomNames,
						userNames: this.resolvedUserNames,
						kioskNames: this.resolvedKioskNames
					})
					return (
						actor?.profile?.display_name?.toLowerCase()?.includes(q) ||
						String(actor?.id || '').toLowerCase().includes(q) ||
						auditUserLabel(actor, t).toLowerCase().includes(q) ||
						entry.type?.toLowerCase()?.includes(q) ||
						description.categoryLabel?.toLowerCase()?.includes(q) ||
						description.reference?.toLowerCase()?.includes(q) ||
						description.message?.toLowerCase()?.includes(q) ||
						JSON.stringify(entry.data)?.toLowerCase()?.includes(q)
					)
				})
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
		onPageSizeChange(pageSize) {
			if (this.debouncedSearch) this.debouncedSearch.cancel()
			this.pageSize = pageSize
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
			margin: 0
			flex: 1 1 auto
			min-width: 0

		.search-bar
			max-width: 100%
			gap: 6px
			padding-right: 4px
			+above('m')
				width: 480px
			+below('m')
				width: 100%

			.scope-toggle
				display: inline-flex
				align-items: center
				background-color: #f1f5f9
				padding: 2px
				border-radius: 3px
				flex: none
				width: auto
				max-width: none
				height: 28px
				box-sizing: border-box
				+below('m')
					.btn-scope
						padding: 0 8px
						font-size: 11px

				.btn-scope
					border: none
					background: transparent
					padding: 0 10px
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
					min-width: 0

					&:hover:not(.active)
						color: #333333
						background-color: rgba(0, 0, 0, 0.04)

					&.active
						background: #ffffff
						color: var(--color-primary, #2185d0)
						font-weight: 600
						box-shadow: 0 1px 2px rgba(0, 0, 0, 0.08)

	.auditlog-list
		display: flex
		flex-direction: column
		flex: 1 1 0
		min-height: 0
		padding: 0 44px
		+below('m')
			padding: 0 16px


.details-prompt
	.prompt-wrapper
		width: 640px
		max-width: min(640px, 94vw)
		max-height: calc(100vh - 48px)
		display: flex
		flex-direction: column
		border-radius: 8px
		overflow: hidden

	.content
		display: flex
		flex-direction: column
		padding: 24px 28px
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
					background-color: #f3f4f6
					color: #334155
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
