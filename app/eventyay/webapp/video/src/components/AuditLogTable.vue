<template lang="pug">
.c-audit-log-table(:class="{'is-scrollable': scrollable}")
	.activity-state.error-state(v-if="error")
		p {{ errorText || $t('Failed to load recent activity') }}
		button.btn-table-action(type="button", @click="emit('retry')") {{ $t('Retry') }}
	.activity-state(v-else-if="entries !== null && rows.length === 0")
		p {{ emptyText || $t('No video activity yet.') }}
	.table-responsive(v-else-if="rows.length > 0")
		table.audit-activity-table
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
					td.activity-when(:title="row.fullTimestamp") {{ row.when }}
					td.activity-user(:class="{muted: !row.hasUser}")
						.activity-user-cell
							avatar.avatar(
								v-if="row.userObj?.profile && (row.userObj.profile.display_name || row.userObj.profile.avatar)",
								:user="row.userObj",
								:size="22"
							)
							span {{ row.user }}
					td.activity-type
						span.activity-type-label
							i.mdi(:class="row.icon", aria-hidden="true")
							span {{ row.categoryLabel }}
					td.activity-ref(:class="{muted: !row.reference}")
						router-link.activity-ref-link(v-if="row.reference && canOpenReference(row.referenceRoute)", :to="row.referenceRoute", @click.stop) {{ row.reference }}
						span(v-else) {{ row.reference || '–' }}
					td.activity-msg {{ row.message }}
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
	kioskNames: {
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

const emit = defineEmits(['retry', 'toggle-sort', 'select', 'user-names', 'kiosk-names'])

const store = useStore()
const fetchedUserNames = ref({})
const fetchedKioskNames = ref({})
const attemptedPersonIds = new Set()
const attemptedKioskIds = new Set()
const failedKioskIds = new Set()
let kioskListLoaded = false
let userFetchRequestId = 0
let isUnmounted = false

const isConnected = computed(() => Boolean(store?.state?.connected))
const liveFeatures = computed(() =>
	store?.state?.world?.live_features || (typeof window !== 'undefined' && window.eventyay?.liveFeatures) || {}
)
const mergedUserNames = computed(() => ({ ...fetchedUserNames.value, ...props.userNames }))
const mergedKioskNames = computed(() => ({ ...fetchedKioskNames.value, ...props.kioskNames }))

const rows = computed(() => {
	if (!Array.isArray(props.entries)) return []
	return formatAuditRows(props.entries, {
		t: translate,
		localize,
		roomNames: props.roomNames,
		userNames: mergedUserNames.value,
		kioskNames: mergedKioskNames.value,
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
	const isAdmin = Boolean(store?.getters?.isAdminMode)
	const hasPerm = store?.getters?.hasPermission
	if (route.name === 'admin:kiosks:item') {
		return Boolean(liveFeatures.value?.kiosks && (isAdmin || (typeof hasPerm === 'function' && hasPerm('world:kiosks.manage'))))
	}
	if (isAdmin) return true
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

async function resolveReferencedKiosks(candidateIds, requestId) {
	if (!candidateIds.length || !liveFeatures.value?.kiosks) return
	const isAdmin = Boolean(store?.getters?.isAdminMode)
	const hasPerm = store?.getters?.hasPermission
	const canListKiosks = isAdmin || (typeof hasPerm === 'function' && hasPerm('world:users.list'))
	const canFetchKiosks = isAdmin || (typeof hasPerm === 'function' && hasPerm('world:kiosks.manage'))
	if (!canListKiosks && !canFetchKiosks) {
		for (const id of candidateIds) attemptedKioskIds.add(id)
		return
	}

	const resolvedKiosks = {}
	const apiErrorCode = error => error?.apiError?.code || error?.code || ''
	try {
		if (canListKiosks && !kioskListLoaded) {
			const res = await api.call('user.list', { type: 'kiosk' })
			if (isUnmounted || requestId !== userFetchRequestId) return
			kioskListLoaded = true
			for (const kiosk of res?.results || []) {
				const name = kiosk?.profile?.display_name
				if (kiosk?.id != null && typeof name === 'string' && name.trim()) {
					resolvedKiosks[String(kiosk.id)] = name.trim()
				}
			}
			for (const id of candidateIds) attemptedKioskIds.add(id)
		} else if (canFetchKiosks) {
			for (const id of candidateIds) {
				try {
					const kiosk = await api.call('user.kiosk.fetch', { id })
					if (isUnmounted || requestId !== userFetchRequestId) return
					attemptedKioskIds.add(id)
					const name = kiosk?.profile?.display_name
					if (typeof name === 'string' && name.trim()) {
						resolvedKiosks[id] = name.trim()
					}
				} catch (error) {
					const code = apiErrorCode(error)
					if (code === 'user.not_found' || code === 'kiosks.disabled') {
						attemptedKioskIds.add(id)
					} else {
						failedKioskIds.add(id)
						if (requestId === userFetchRequestId) {
							console.warn('Could not resolve kiosk referenced in video activity', id, error)
						}
					}
				}
			}
		} else {
			for (const id of candidateIds) attemptedKioskIds.add(id)
		}
	} catch (error) {
		const code = apiErrorCode(error)
		if (code === 'kiosks.disabled') {
			for (const id of candidateIds) attemptedKioskIds.add(id)
			return
		}
		for (const id of candidateIds) failedKioskIds.add(id)
		if (requestId === userFetchRequestId) {
			console.warn('Could not resolve kiosks referenced in video activity', error)
		}
		return
	}

	if (isUnmounted || requestId !== userFetchRequestId || !Object.keys(resolvedKiosks).length) return
	const next = { ...fetchedKioskNames.value, ...resolvedKiosks }
	fetchedKioskNames.value = next
	emit('kiosk-names', next)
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
		!Object.prototype.hasOwnProperty.call(props.kioskNames, id) &&
		!Object.prototype.hasOwnProperty.call(fetchedUserNames.value, id) &&
		!Object.prototype.hasOwnProperty.call(fetchedKioskNames.value, id) &&
		!attemptedPersonIds.has(id)
	)
	const getPendingKioskIds = () => [...profileChangedIds].filter(id =>
		!Object.prototype.hasOwnProperty.call(props.userNames, id) &&
		!Object.prototype.hasOwnProperty.call(fetchedUserNames.value, id) &&
		!Object.prototype.hasOwnProperty.call(props.kioskNames, id) &&
		!Object.prototype.hasOwnProperty.call(fetchedKioskNames.value, id) &&
		!attemptedKioskIds.has(id) &&
		!failedKioskIds.has(id)
	)
	if (!idsToFetch.length && !getPendingKioskIds().length) return

	const requestId = ++userFetchRequestId
	if (idsToFetch.length) {
		const resolved = {}
		const returnedIds = new Set()
		try {
			for (let i = 0; i < idsToFetch.length; i += USER_FETCH_BATCH_SIZE) {
				const batch = idsToFetch.slice(i, i + USER_FETCH_BATCH_SIZE)
				const users = await api.call('user.fetch', { ids: batch })
				if (isUnmounted || requestId !== userFetchRequestId) return
				for (const [id, user] of Object.entries(users || {})) {
					const normalizedId = String(id)
					returnedIds.add(normalizedId)
					const name = user?.profile?.display_name
					if (typeof name === 'string' && name.trim()) {
						resolved[normalizedId] = name.trim()
					}
				}
			}
			if (isUnmounted || requestId !== userFetchRequestId) return
			for (const id of idsToFetch) attemptedPersonIds.add(id)
			const nextUsers = { ...fetchedUserNames.value }
			let usersChanged = false
			for (const id of idsToFetch) {
				if (returnedIds.has(id)) {
					const nextName = resolved[id] || ''
					if (nextUsers[id] !== nextName) {
						nextUsers[id] = nextName
						usersChanged = true
					}
				}
			}
			if (usersChanged) {
				fetchedUserNames.value = nextUsers
				emit('user-names', nextUsers)
			}
		} catch (error) {
			if (requestId === userFetchRequestId) {
				console.warn('Could not resolve users referenced in video activity', error)
			}
			return
		}
	}

	const kioskCandidateIds = getPendingKioskIds()
	await resolveReferencedKiosks(kioskCandidateIds, requestId)
}

watch(() => props.entries, entries => {
	resolveReferencedUsers(entries)
}, { immediate: true })

watch(isConnected, connected => {
	if (connected) {
		failedKioskIds.clear()
		if (Array.isArray(props.entries)) {
			resolveReferencedUsers(props.entries)
		}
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

	.table-responsive
		width: 100%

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

		.sort-indicator
			font-size: 10px
			opacity: 0.8

	.audit-activity-table
		width: 100%
		min-width: 560px
		border-collapse: collapse
		text-align: left

		th
			background-color: #ffffff
			text-transform: uppercase
			color: #64748b
			font-weight: 600
			font-size: 11px
			height: auto
			padding: 10px 14px
			border-bottom: 1px solid #e5e7eb
			white-space: nowrap

		td
			font-size: 13px
			color: #222222
			height: auto
			padding: 12px 14px
			border-bottom: 1px solid #f3f4f6
			vertical-align: middle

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
</style>
