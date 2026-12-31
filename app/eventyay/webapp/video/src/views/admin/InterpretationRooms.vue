<template lang="pug">
.c-interpretation-rooms
	.error(v-if="error") {{ error }}
	bunt-progress-circular(v-else-if="loading", size="huge", :page="true")
	p.empty(v-else-if="!rooms.length") {{ $t('This event has no rooms yet.') }}
	.rooms-list(v-else)
		.list-header
			.col-name {{ $t('Name') }}
			.col-meta {{ $t('Interpretation') }}
		p.empty(v-if="!visibleRooms.length") {{ $t('No rooms match this search.') }}
		.list-body(v-else)
			.room-card(v-for="room in visibleRooms", :key="room.id")
				.col-name {{ room.name }}
				.col-meta
					.service-badge(:class="serviceClass(room)")
						img.interpreter-logo(v-if="room.logo_url", :src="room.logo_url", alt="")
						i.mdi.mdi-translate-off(v-else, aria-hidden="true")
						span {{ room.service_muted ? $t('Not configured') : serviceText(room) }}
					.lang-badges(v-if="visibleLanguages(room).length")
						span.lang-badge(v-for="lang in visibleLanguages(room)", :key="lang") {{ lang }}
						span.lang-badge(v-if="extraLanguageCount(room)", :title="room.languages.join(', ')") +{{ extraLanguageCount(room) }}
					.actions
						a.action-link(
							v-if="room.external_url && room.external_label",
							:href="room.external_url",
							target="_blank",
							rel="noopener noreferrer"
						)
							| {{ room.external_label }}
							i.mdi.mdi-open-in-new(aria-hidden="true")
						button.action-link(
							v-if="room.can_sync",
							type="button",
							:disabled="acting",
							@click="runAction(room, 'sync/')"
						) {{ $t('Sync') }}
						router-link.action-btn(
							v-if="canConfigure",
							:to="{ name: 'admin:rooms:item', params: { roomId: room.id } }"
						) {{ $t('Configure') }}
	p.action-error(v-if="actionError || refreshFailed", role="status") {{ actionError || $t('Could not refresh interpretation rooms.') }}
</template>
<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useStore } from 'vuex'
import api from 'lib/api'
import { localize } from '../../i18n.js'
import { apiErrorDetail, interpretationAuthHeaders, interpretationApiUrl, interpretationRouting } from 'lib/interpretation-api'

const REQUEST_TIMEOUT_MS = 20000

const props = defineProps({
	active: { type: Boolean, default: true },
	search: { type: String, default: '' },
	statusFilter: { type: String, default: 'all' }
})

const store = useStore()
const rooms = ref([])
const loading = ref(true)
const error = ref('')
const refreshFailed = ref(false)
const actionError = ref('')
const acting = ref(false)
let stopConnectedWatch = null
let pendingConnection = null
let latestLoad = 0

const canConfigure = computed(() => Boolean(
	store.getters.isAdminMode || store.getters.hasPermission?.('room:update')
))

const visibleRooms = computed(() => {
	const query = props.search.trim().toLowerCase()
	return rooms.value.filter((room) => {
		const matchesQuery = !query || String(room.name || '').toLowerCase().includes(query)
		const matchesStatus = props.statusFilter === 'all' || room.status_key === props.statusFilter
		return matchesQuery && matchesStatus
	})
})

function serviceText(room) {
	if (room.status_key === 'running' || room.status_key === 'idle') {
		return `${room.service_label} · ${room.status_label}`
	}
	return room.service_label
}

function serviceClass(room) {
	return {
		muted: room.service_muted,
		running: room.status_key === 'running',
		...(room.badge ? { [room.badge]: true } : {})
	}
}

function visibleLanguages(room) {
	return Array.isArray(room.languages) ? room.languages.slice(0, 2) : []
}

function extraLanguageCount(room) {
	const count = Array.isArray(room.languages) ? room.languages.length : 0
	return count > 2 ? count - 2 : 0
}

function listUrl() {
	const { organizer, event } = interpretationRouting(store)
	if (!organizer || !event) return null
	return `/api/v1/organizers/${organizer}/events/${event}/interpretation/`
}

function blankStatus() {
	return {
		status_key: 'not-configured',
		status_label: '',
		service_label: '',
		service_muted: true,
		languages: [],
		logo_url: '',
		badge: '',
		external_url: '',
		external_label: '',
		can_sync: false
	}
}

function roomDisplayName(room) {
	const name = localize(room?.name)
	if (typeof name === 'string' && name) return name
	return String(room?.id || '')
}

function whenConnected() {
	if (store.state.connected && api) return Promise.resolve()
	if (pendingConnection) return pendingConnection
	pendingConnection = new Promise((resolve) => {
		const stop = store.watch(
			(state) => state.connected,
			(connected) => {
				if (connected && api) stopConnectedWatch()
			}
		)
		stopConnectedWatch = () => {
			stop()
			stopConnectedWatch = null
			pendingConnection = null
			resolve()
		}
	})
	return pendingConnection
}

async function fetchWithTimeout(url, options) {
	const controller = new AbortController()
	const timer = setTimeout(() => controller.abort(), REQUEST_TIMEOUT_MS)
	try {
		return await fetch(url, { ...options, signal: controller.signal })
	} finally {
		clearTimeout(timer)
	}
}

function statusFromRow(row) {
	const status = blankStatus()
	if (!row || typeof row !== 'object') return status
	status.status_key = typeof row.status_key === 'string' ? row.status_key : status.status_key
	status.status_label = typeof row.status_label === 'string' ? row.status_label : ''
	status.service_label = typeof row.service_label === 'string' ? row.service_label : ''
	status.service_muted = Boolean(row.service_muted)
	status.languages = Array.isArray(row.languages) ? row.languages.filter((lang) => typeof lang === 'string') : []
	status.logo_url = typeof row.logo_url === 'string' ? row.logo_url : ''
	status.badge = typeof row.badge === 'string' ? row.badge : ''
	status.external_url = typeof row.external_url === 'string' ? row.external_url : ''
	status.external_label = typeof row.external_label === 'string' ? row.external_label : ''
	status.can_sync = Boolean(row.can_sync)
	return status
}

function indexOverlay(payload) {
	if (Array.isArray(payload)) {
		const indexed = {}
		payload.forEach((row) => {
			if (row && row.id != null) indexed[String(row.id)] = row
		})
		return indexed
	}
	if (payload && typeof payload === 'object') return payload
	return null
}

async function loadCoreRooms() {
	const listed = await api.call('room.config.list')
	if (!Array.isArray(listed)) {
		throw new Error('Room list was not an array')
	}
	return listed
}

async function loadOverlay() {
	const url = listUrl()
	if (!url) return null
	try {
		const headers = await interpretationAuthHeaders(false)
		const response = await fetchWithTimeout(url, { headers, credentials: 'include' })
		const data = await response.json().catch(() => null)
		if (!response.ok || !data || indexOverlay(data.rooms) == null) {
			console.error('Failed to load interpretation status', { url, status: response.status })
			return null
		}
		return indexOverlay(data.rooms)
	} catch (err) {
		console.error('Failed to load interpretation status', err)
		return null
	}
}

function keptStatus(room) {
	if (!room) return blankStatus()
	return {
		status_key: room.status_key,
		status_label: room.status_label,
		service_label: room.service_label,
		service_muted: room.service_muted,
		languages: room.languages,
		logo_url: room.logo_url,
		badge: room.badge,
		external_url: room.external_url,
		external_label: room.external_label,
		can_sync: room.can_sync
	}
}

function mergeRooms(listed, overlay, previous) {
	const previousById = Object.fromEntries(previous.map((room) => [String(room.id), room]))
	return listed.map((room) => {
		const id = String(room.id)
		const status = overlay ? statusFromRow(overlay[id]) : keptStatus(previousById[id])
		return { id: room.id, name: roomDisplayName(room), ...status }
	})
}

async function loadRooms({ preserveOnFailure = false } = {}) {
	const load = ++latestLoad
	if (!preserveOnFailure) {
		loading.value = true
		error.value = ''
	}
	try {
		await whenConnected()
		if (load !== latestLoad) return
		const listed = await loadCoreRooms()
		if (load !== latestLoad) return
		const overlay = await loadOverlay()
		if (load !== latestLoad) return
		rooms.value = mergeRooms(listed, overlay, rooms.value)
		refreshFailed.value = !overlay
		error.value = ''
	} catch (err) {
		console.error('Failed to load interpretation rooms', err)
		if (load !== latestLoad) return
		if (preserveOnFailure && rooms.value.length) {
			refreshFailed.value = true
			return
		}
		error.value = 'Could not load interpretation rooms.'
	} finally {
		if (load === latestLoad) loading.value = false
	}
}

async function runAction(room, suffix) {
	const url = interpretationApiUrl(store, room.id, suffix)
	if (!url) {
		actionError.value = 'Interpretation API route unavailable'
		return
	}
	acting.value = true
	actionError.value = ''
	try {
		const headers = await interpretationAuthHeaders(true)
		const response = await fetchWithTimeout(url, { method: 'POST', headers, credentials: 'include' })
		const data = await response.json().catch(() => null)
		if (!response.ok) {
			console.error('Interpretation room action failed', { url, status: response.status })
			actionError.value = apiErrorDetail(data) || 'Could not update this room.'
			return
		}
		await loadRooms({ preserveOnFailure: true })
	} catch (err) {
		console.error('Interpretation room action failed', err)
		actionError.value = 'Could not update this room.'
	} finally {
		acting.value = false
	}
}

onMounted(() => {
	loadRooms()
})

watch(() => props.active, active => {
	if (active) loadRooms({ preserveOnFailure: true })
})

onBeforeUnmount(() => {
	latestLoad++
	if (stopConnectedWatch) stopConnectedWatch()
})
</script>
<style lang="stylus">
.c-interpretation-rooms
	display: flex
	flex-direction: column
	flex: 1 1 auto
	min-height: 0
	min-width: 0
	background: #fff
	.error, .empty, .action-error
		padding: 8px 12px
		color: #666
	.action-error
		color: #92400e
	.rooms-list
		display: flex
		flex-direction: column
		flex: 1 1 auto
		min-height: 0
		min-width: 0
		overflow: hidden
	.list-header, .room-card
		display: flex
		align-items: center
		gap: 12px
		box-sizing: border-box
		padding: 0 12px
		min-width: 0
	.list-header
		flex: none
		height: 40px
		font-size: 14px
		font-weight: 700
		color: #222222
		border-bottom: 2px solid #e7e7e7
	.list-body
		flex: 1 1 auto
		min-height: 0
		overflow-x: hidden
		overflow-y: auto
		-webkit-overflow-scrolling: touch
	.room-card
		flex: none
		width: 100%
		height: auto
		min-height: 48px
		border-bottom: 1px solid #e7e7e7
		font-size: 14px
		color: #222222
		&:hover
			background: #f5f5f5
	.col-name
		flex: 1 1 auto
		min-width: 0
		overflow: hidden
		text-overflow: ellipsis
		white-space: nowrap
	.col-meta
		flex: none
		max-width: none
		display: flex
		align-items: center
		justify-content: flex-end
		flex-wrap: nowrap
		gap: 8px
		min-width: 0
	.list-header .col-meta
		justify-content: flex-end
	.service-badge
		display: inline-flex
		align-items: center
		gap: 6px
		flex: none
		max-width: 260px
		min-width: 0
		padding: 4px 10px
		border-radius: 999px
		font-size: 12px
		line-height: 16px
		background: #f5f5f5
		color: #555
		border: 1px solid #e7e7e7
		box-sizing: border-box
		span
			min-width: 0
			overflow: hidden
			text-overflow: ellipsis
			white-space: nowrap
		.mdi
			font-size: 14px
			flex: none
		img.interpreter-logo
			height: 18px
			width: auto
			max-width: 22px
			flex: none
			display: block
		&.muted
			color: #888
		&.voxbento
			background: #eef2ff
			color: #3730a3
			border-color: #e0e7ff
		&.manual
			background: #ecfdf5
			color: #0f766e
			border-color: #ccfbf1
		&.running
			background: #e8f5e9
			color: #1b5e20
			border-color: #e8f5e9
	.lang-badges
		display: inline-flex
		align-items: center
		gap: 6px
		flex: none
		flex-wrap: wrap
	.lang-badge
		display: inline-flex
		align-items: center
		padding: 4px 8px
		border-radius: 999px
		font-size: 12px
		line-height: 16px
		background: #f8fafc
		color: #475569
		border: 1px solid #e2e8f0
	.actions
		display: inline-flex
		align-items: center
		gap: 8px
		flex: none
	.action-link
		display: inline-flex
		align-items: center
		gap: 4px
		border: none
		background: transparent
		color: #2185d0
		font-size: 13px
		text-decoration: none
		white-space: nowrap
		cursor: pointer
		padding: 0
		.mdi
			font-size: 14px
		&:hover
			text-decoration: underline
		&:disabled
			color: #999
			cursor: default
			text-decoration: none
	.action-btn
		display: inline-flex
		align-items: center
		justify-content: center
		height: 32px
		padding: 0 14px
		border: 1px solid #2185d0
		border-radius: 4px
		background: #2185d0
		color: #fff
		font-size: 13px
		line-height: 1
		text-decoration: none
		white-space: nowrap
		box-sizing: border-box
		&:hover
			background: #1a6da8
			border-color: #1a6da8
			color: #fff

@css {
	@container admin-content (max-width: 720px) {
		.c-interpretation-rooms .list-header {
			display: none;
		}
		.c-interpretation-rooms .list-body {
			display: flex;
			flex-direction: column;
			align-items: stretch;
			gap: 12px;
			padding: 12px 16px 20px;
			box-sizing: border-box;
		}
		.c-interpretation-rooms .room-card {
			flex: none;
			width: 100%;
			height: auto;
			min-height: min-content;
			overflow: visible;
			flex-direction: column;
			align-items: stretch;
			gap: 10px;
			padding: 16px;
			border: 1px solid #e7e7e7;
			border-radius: 6px;
			border-bottom: 1px solid #e7e7e7;
			background: #fff;
		}
		.c-interpretation-rooms .room-card:hover {
			background: #fff;
		}
		.c-interpretation-rooms .col-name {
			flex: none;
			width: 100%;
			white-space: normal;
			overflow: visible;
			text-overflow: clip;
			font-size: 15px;
			font-weight: 600;
			line-height: 1.35;
		}
		.c-interpretation-rooms .col-meta {
			flex: none;
			width: 100%;
			max-width: none;
			flex-direction: column;
			align-items: flex-start;
			justify-content: flex-start;
			gap: 10px;
		}
		.c-interpretation-rooms .service-badge {
			max-width: 100%;
		}
		.c-interpretation-rooms .actions {
			width: 100%;
			display: flex;
			flex-wrap: wrap;
			padding-top: 8px;
			border-top: 1px solid #f0f0f0;
		}
		.c-interpretation-rooms .action-link {
			flex: 1 1 auto;
			justify-content: center;
			min-height: 36px;
		}
		.c-interpretation-rooms .action-btn {
			flex: 1 1 100%;
			width: 100%;
			height: 36px;
		}
	}
	@media (max-width: 720px) {
		.c-interpretation-rooms .list-header {
			display: none;
		}
		.c-interpretation-rooms .list-body {
			display: flex;
			flex-direction: column;
			align-items: stretch;
			gap: 12px;
			padding: 12px 16px 20px;
			box-sizing: border-box;
		}
		.c-interpretation-rooms .room-card {
			flex: none;
			width: 100%;
			height: auto;
			min-height: min-content;
			overflow: visible;
			flex-direction: column;
			align-items: stretch;
			gap: 10px;
			padding: 16px;
			border: 1px solid #e7e7e7;
			border-radius: 6px;
			border-bottom: 1px solid #e7e7e7;
			background: #fff;
		}
		.c-interpretation-rooms .room-card:hover {
			background: #fff;
		}
		.c-interpretation-rooms .col-name {
			flex: none;
			width: 100%;
			white-space: normal;
			overflow: visible;
			text-overflow: clip;
			font-size: 15px;
			font-weight: 600;
			line-height: 1.35;
		}
		.c-interpretation-rooms .col-meta {
			flex: none;
			width: 100%;
			max-width: none;
			flex-direction: column;
			align-items: flex-start;
			justify-content: flex-start;
			gap: 10px;
		}
		.c-interpretation-rooms .service-badge {
			max-width: 100%;
		}
		.c-interpretation-rooms .actions {
			width: 100%;
			display: flex;
			flex-wrap: wrap;
			padding-top: 8px;
			border-top: 1px solid #f0f0f0;
		}
		.c-interpretation-rooms .action-link {
			flex: 1 1 auto;
			justify-content: center;
			min-height: 36px;
		}
		.c-interpretation-rooms .action-btn {
			flex: 1 1 100%;
			width: 100%;
			height: 36px;
		}
	}
}
</style>
