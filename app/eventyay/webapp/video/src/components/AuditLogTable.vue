<template lang="pug">
.c-audit-log-table(:class="{'is-scrollable': scrollable}")
	.activity-state.error-state(v-if="error")
		p {{ errorText || $t('Failed to load recent activity') }}
		button.btn-table-action(type="button", @click="$emit('retry')") {{ $t('Retry') }}
	.activity-state(v-else-if="entries !== null && rows.length === 0")
		p {{ emptyText || $t('No video activity yet.') }}
	template(v-else-if="rows.length > 0")
		.mobile-sort-bar(v-if="sortable")
			button.sort-header.mobile-sort-button(
				type="button",
				:title="$t('Sort by timestamp')",
				:aria-label="order === 'desc' ? $t('Sort ascending') : $t('Sort descending')",
				@click="emit('toggle-sort')"
			)
				span {{ $t('When') }}
				span.sort-indicator {{ order === 'desc' ? '▼' : '▲' }}
		.table-responsive
			table.overview-table.audit-activity-table
				thead
					tr
						th.col-when
							button.sort-header(
								v-if="sortable",
								type="button",
								:title="$t('Sort by timestamp')",
								:aria-label="order === 'desc' ? $t('Sort ascending') : $t('Sort descending')",
								@click="emit('toggle-sort')"
							)
								span {{ $t('When') }}
								span.sort-indicator {{ order === 'desc' ? '▼' : '▲' }}
							span(v-else) {{ $t('When') }}
						th.col-user {{ $t('User') }}
						th.col-type {{ $t('Type') }}
						th.col-ref {{ $t('Reference') }}
						th.col-msg {{ $t('Message') }}
				tbody
					tr(
						v-for="row in rows",
						:key="row.id",
						:class="{'is-interactive': interactive}",
						:tabindex="interactive ? 0 : undefined",
						:role="interactive ? 'button' : undefined",
						:aria-label="interactive ? `${row.entry.type}: ${row.message}` : undefined",
						@click="onRowActivate(row)",
						@keydown.enter.self.prevent="onRowActivate(row)",
						@keydown.space.self.prevent="onRowActivate(row)"
					)
						td.activity-when(:data-label="$t('When')", :title="row.fullTimestamp") {{ row.when }}
						td.activity-user(:data-label="$t('User')", :class="{muted: !row.hasUser}")
							.activity-user-cell
								avatar.avatar(
									v-if="row.userObj?.profile && (row.userObj.profile.display_name || row.userObj.profile.avatar)",
									:user="row.userObj",
									:size="22"
								)
								span {{ row.user }}
						td.activity-type(:data-label="$t('Type')")
							span.activity-type-label
								i.mdi(:class="row.icon", aria-hidden="true")
								span {{ row.categoryLabel }}
						td.activity-ref(:data-label="$t('Reference')", :class="{muted: !row.reference}")
							router-link.activity-ref-link(v-if="row.reference && canOpenReference(row.referenceRoute)", :to="row.referenceRoute", @click.stop) {{ row.reference }}
							span(v-else) {{ row.reference || '–' }}
						td.activity-msg(:data-label="$t('Message')") {{ row.message }}
</template>
<script setup>
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useStore } from 'vuex'
import api from 'lib/api'
import { localize, translate } from 'i18n'
import moment from 'lib/timetravelMoment'
import Avatar from 'components/Avatar'
import { extractReferencedUserIds, formatAuditRows } from 'lib/audit-log-display'

const USER_FETCH_BATCH_SIZE = 100

const props = defineProps({
	entries: {
		type: Array,
		default: null
	},
	error: {
		type: Boolean,
		default: false
	},
	roomNames: {
		type: Object,
		default: () => ({})
	},
	userNames: {
		type: Object,
		default: () => ({})
	},
	sortable: {
		type: Boolean,
		default: false
	},
	order: {
		type: String,
		default: 'desc'
	},
	interactive: {
		type: Boolean,
		default: false
	},
	scrollable: {
		type: Boolean,
		default: false
	},
	emptyText: {
		type: String,
		default: ''
	},
	errorText: {
		type: String,
		default: ''
	}
})

const emit = defineEmits(['retry', 'toggle-sort', 'select', 'user-names'])

const store = useStore()
const fetchedUserNames = ref({})
let userFetchRequestId = 0
let isUnmounted = false

const isConnected = computed(() => Boolean(store?.state?.connected))
const mergedUserNames = computed(() => ({ ...fetchedUserNames.value, ...props.userNames }))

const rows = computed(() => {
	if (!Array.isArray(props.entries)) return []
	return formatAuditRows(props.entries, {
		t: translate,
		localize,
		roomNames: props.roomNames,
		userNames: mergedUserNames.value,
		formatWhen: ts => {
			const m = moment(ts)
			return m.isValid() ? m.format('MMM D, HH:mm') : '–'
		},
		formatFullWhen: ts => {
			const m = moment(ts)
			return m.isValid() ? m.format('LLLL') : ''
		}
	})
})

function canOpenReference(route) {
	if (!route) return false
	if (store?.getters?.isAdminMode) return true
	const hasPerm = store?.getters?.hasPermission
	if (typeof hasPerm !== 'function') return false
	if (route.name === 'admin:rooms:item') return hasPerm('room:update')
	if (route.name === 'admin:user' || route.name === 'admin:users') return hasPerm('world:users.list')
	if (route.name === 'admin:config') return hasPerm('world:update')
	return false
}

function onRowActivate(row) {
	if (!props.interactive) return
	emit('select', row.entry)
}

async function resolveReferencedUsers(entries) {
	if (!isConnected.value || !Array.isArray(entries) || !entries.length) return
	const profileChangedIds = new Set(
		entries
			.filter(entry => entry?.type === 'auth.user.profile.changed' && entry?.data?.object != null)
			.map(entry => String(entry.data.object))
	)
	const idsToFetch = extractReferencedUserIds(entries).filter(id =>
		!Object.prototype.hasOwnProperty.call(props.userNames, id) &&
		(profileChangedIds.has(id) || !Object.prototype.hasOwnProperty.call(fetchedUserNames.value, id))
	)
	if (!idsToFetch.length) return

	const requestId = ++userFetchRequestId
	const resolved = {}
	try {
		for (let i = 0; i < idsToFetch.length; i += USER_FETCH_BATCH_SIZE) {
			const batch = idsToFetch.slice(i, i + USER_FETCH_BATCH_SIZE)
			const users = await api.call('user.fetch', { ids: batch })
			if (isUnmounted || requestId !== userFetchRequestId) return
			for (const [id, user] of Object.entries(users || {})) {
				const name = user?.profile?.display_name
				if (typeof name === 'string' && name.trim()) {
					resolved[String(id)] = name.trim()
				}
			}
		}
		if (isUnmounted || requestId !== userFetchRequestId) return
		const next = { ...fetchedUserNames.value }
		for (const id of idsToFetch) {
			next[id] = resolved[id] || ''
		}
		fetchedUserNames.value = next
		emit('user-names', next)
	} catch (error) {
		if (requestId === userFetchRequestId) {
			console.warn('Could not resolve users referenced in video activity', error)
		}
	}
}

watch(() => props.entries, entries => {
	resolveReferencedUsers(entries)
}, { immediate: true })

watch(isConnected, connected => {
	if (connected && Array.isArray(props.entries)) {
		resolveReferencedUsers(props.entries)
	}
})

onBeforeUnmount(() => {
	isUnmounted = true
	userFetchRequestId++
})
</script>
<style lang="stylus">
.c-audit-log-table
	background-color: #ffffff
	min-width: 0

	&.is-scrollable
		display: flex
		flex-direction: column
		flex: 1 1 0
		min-height: 0
		overflow: hidden

		.table-responsive
			flex: 1 1 auto
			min-height: 0
			overflow: auto

		.audit-activity-table thead th
			position: sticky
			top: 0
			z-index: 1
			box-shadow: inset 0 -2px 0 #e7e7e7
			border-bottom: none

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

	.mobile-sort-bar
		display: none
		+below('s')
			display: flex
			justify-content: flex-end
			padding: 8px 12px 4px

	.sort-header
		display: inline-flex
		align-items: center
		gap: 6px
		background: transparent
		border: none
		padding: 0
		font: inherit
		text-transform: inherit
		color: inherit
		cursor: pointer
		user-select: none

		&:hover
			color: var(--color-primary, #2185d0)

		&:focus-visible
			outline: 2px solid var(--color-primary, #2185d0)
			outline-offset: 2px

		&.mobile-sort-button
			padding: 4px 10px
			border: 1px solid #d1d5db
			border-radius: 6px
			background: #ffffff
			font-size: 12px
			font-weight: 600
			color: #475569

			&:hover
				border-color: var(--color-primary, #2185d0)

		.sort-indicator
			font-size: 10px
			opacity: 0.8

	.audit-activity-table
		th
			text-transform: uppercase
			color: #64748b
			font-weight: 600
			font-size: 11px
			height: auto
			padding: 10px 14px
			border-bottom: 1px solid #e5e7eb

		td
			font-size: 13px
			color: #222222
			height: auto
			border-bottom: 1px solid #f3f4f6
			+above('s')
				padding: 12px 14px

		tbody tr:last-child td
			border-bottom: none

		tbody tr:hover td
			background-color: #f8fafc

		tbody tr.is-interactive
			cursor: pointer
			transition: background-color 0.1s ease

			&:focus-visible
				outline: 2px solid var(--color-primary, #2185d0)
				outline-offset: -2px

		.activity-when
			white-space: nowrap

		.activity-user-cell
			display: inline-flex
			align-items: center
			gap: 8px

			.avatar
				width: 22px
				height: 22px
				flex-shrink: 0
				margin: 0

		.activity-type-label
			display: inline-flex
			align-items: center
			gap: 4px
			padding: 2px 8px
			border-radius: 12px
			font-size: 11px
			font-weight: 600
			white-space: nowrap
			background-color: #f3f4f6
			color: #475569

			.mdi
				font-size: 13px

		.activity-ref
			overflow-wrap: anywhere

			.activity-ref-link
				color: var(--color-primary, #2185d0)
				font-weight: 500
				text-decoration: none

				&:hover
					text-decoration: underline

		.activity-msg
			overflow-wrap: anywhere

		.muted
			color: #94a3b8
			font-weight: 400

		+above('s')
			min-width: 640px
</style>
