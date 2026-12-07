<template lang="pug">
.c-interpretation-rooms
	.content-pending(v-if="showConnectionLost && (loading || error)")
		connection-lost-prompt(@retry="loadRooms")
	.error(v-else-if="error") {{ error }}
	p.empty(v-else-if="!loading && !rooms.length") {{ $t('This event has no rooms yet.') }}
	.rooms-list(v-else-if="!loading")
		.list-header
			.col-name {{ $t('Name') }}
			.col-meta {{ $t('Interpretation') }}
		.list-body
			.room-card(v-for="room in visibleRooms", :key="room.id")
				.col-name {{ room.name }}
				.col-meta
					.service-badge(:class="serviceClass(room)")
						VoxbentoLogo(v-if="room.logo === 'voxbento'")
						ManualLogo(v-else-if="room.logo === 'manual'")
						i.mdi.mdi-translate-off(v-else, aria-hidden="true")
						span {{ room.service_muted ? $t('Not configured') : serviceText(room) }}
					.lang-badges(v-if="visibleLanguages(room).length")
						span.lang-badge(v-for="lang in visibleLanguages(room)", :key="lang") {{ lang }}
						span.lang-badge(v-if="extraLanguageCount(room)", :title="room.languages.join(', ')") +{{ extraLanguageCount(room) }}
					.actions
						a.action-link(
							v-if="room.voxbento_room_url",
							:href="room.voxbento_room_url",
							target="_blank",
							rel="noopener noreferrer"
						)
							| {{ $t('Open VoxBento') }}
							i.mdi.mdi-open-in-new(aria-hidden="true")
						button.action-link(
							v-if="room.can_sync",
							type="button",
							:disabled="acting",
							@click="runAction(room, 'sync/')"
						) {{ $t('Sync') }}
						router-link.action-btn(:to="{ name: 'admin:rooms:item', params: { roomId: room.id } }") {{ $t('Configure') }}
	p.action-error(v-if="actionError") {{ actionError }}
</template>
<script setup>
import { computed, onMounted, ref } from 'vue'
import { useStore } from 'vuex'
import { apiErrorDetail, interpretationAuthHeaders, interpretationApiUrl, interpretationRouting } from 'lib/interpretation-api'
import VoxbentoLogo from './interpretation/VoxbentoLogo.vue'
import ManualLogo from './interpretation/ManualLogo.vue'
import ConnectionLostPrompt from 'components/ConnectionLostPrompt'

const props = defineProps({
	search: { type: String, default: '' },
	statusFilter: { type: String, default: 'all' }
})

const store = useStore()
const connected = computed(() => store.state.connected)
const showConnectionLost = computed(() => store.state.showConnectionLost)
const rooms = ref([])
const loading = ref(true)
const error = ref('')
const actionError = ref('')
const acting = ref(false)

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
		voxbento: room.logo === 'voxbento',
		manual: room.logo === 'manual'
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

async function loadRooms() {
	const url = listUrl()
	if (!url) {
		loading.value = false
		error.value = 'Interpretation API route unavailable'
		return
	}
	loading.value = true
	error.value = ''
	try {
		const headers = await interpretationAuthHeaders(false)
		const response = await fetch(url, { headers, credentials: 'include' })
		const data = await response.json().catch(() => ({}))
		if (!response.ok) {
			error.value = apiErrorDetail(data) || 'Could not load interpretation rooms.'
			rooms.value = []
			return
		}
		rooms.value = Array.isArray(data.rooms) ? data.rooms : []
	} catch (err) {
		console.error('Failed to load interpretation rooms', err)
		error.value = 'Could not load interpretation rooms.'
		rooms.value = []
	} finally {
		loading.value = false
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
		const response = await fetch(url, { method: 'POST', headers, credentials: 'include' })
		const data = await response.json().catch(() => ({}))
		if (!response.ok) {
			actionError.value = apiErrorDetail(data) || 'Could not update this room.'
			return
		}
		await loadRooms()
	} catch (err) {
		console.error('Interpretation room action failed', err)
		actionError.value = 'Could not update this room.'
	} finally {
		acting.value = false
	}
}

onMounted(loadRooms)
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
		color: #333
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
		color: #333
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
		svg.interpreter-logo-voxbento
			width: 22px
			height: 18px
			flex: none
		svg.interpreter-logo-manual
			width: 18px
			height: 18px
			flex: none
			border-radius: 4px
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
