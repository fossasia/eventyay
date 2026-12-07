<template lang="pug">
.c-admin-rooms
	.ui-page-header
		.title-row
			h2 {{ $t('Rooms & Stages') }}
			VideoProviderDropdown.create-room-mobile(
				:label="$t('Create Room')",
				:show-empty-message="true",
				@select="createRoomWithProvider"
			)
		.header-filters
			VideoProviderDropdown.create-room-desktop(
				:label="$t('Create Room')",
				:show-empty-message="true",
				@select="createRoomWithProvider"
			)
			bunt-input.search(name="search", :placeholder="$t('Search rooms')", icon="search", v-model="search")
		organiser-module-nav
	.content-pending(v-if="showConnectionLost && !rooms && !error")
		connection-lost-prompt(@retry="ensureConnectedAndFetch")
	.error(v-else-if="error")
		span {{ $t('Failed to load rooms.') }}
		span(v-if="errorCode")  ({{ errorCode }})
		span(v-if="errorCode === 'protocol.denied'")  {{ $t('You likely lack admin permissions.') }}
	.rooms-list(v-else-if="rooms")
		.header
			.drag
			.name {{ $t('Name') }}
			.type {{ $t('Room Type') }}
		SlickList.tbody(v-if="rooms", v-model:list="rooms", lockAxis="y", :useDragHandle="true", helperClass="sorting-helper", v-scrollbar.y="", @update:list="onListSort")
			RoomListItem(
				v-for="(room, index) of rooms",
				:index="index",
				:key="room.id",
				:room="room",
				:to="getRoomTargetRoute(room)",
				:disabled="!!search",
				v-show="isRoomVisible(room)"
			)
</template>
<script>
import api from 'lib/api'
import fuzzysearch from 'lib/fuzzysearch'
import { isChatManagedRoom, mergeReorderedIds } from 'lib/room-types'
import { mapGetters, mapState } from 'vuex'
import { SlickList } from 'vue-slicksort'
import VideoProviderDropdown from 'components/VideoProviderDropdown'
import RoomListItem from './RoomListItem'
import ConnectionLostPrompt from 'components/ConnectionLostPrompt'
import OrganiserModuleNav from 'components/OrganiserModuleNav'

export default {
	name: 'AdminRooms',
	components: { SlickList, RoomListItem, VideoProviderDropdown, ConnectionLostPrompt, OrganiserModuleNav },
	data() {
		return {
			allRooms: null,
			rooms: null,
			search: '',
			error: null,
			errorCode: null,
			_unwatchConnected: null
		}
	},
	watch: {
		'$store.state.rooms'(storeRooms) {
			if (!Array.isArray(this.allRooms) || !Array.isArray(storeRooms)) return
			const currentIds = this.allRooms.map(r => r.id)
			const storeIds = storeRooms.map(r => r.id)
			const changed =
				currentIds.length !== storeIds.length ||
				currentIds.some((id, i) => id !== storeIds[i])
			if (changed) {
				this.fetchRooms()
			}
		}
	},
	async created() {
		await this.ensureConnectedAndFetch()
	},
	beforeUnmount() {
		if (this._unwatchConnected) this._unwatchConnected()
	},
	computed: {
		...mapState(['connected', 'showConnectionLost']),
		...mapGetters(['eventRouting', 'hasPermission']),
	},
	methods: {
		visibleRooms(rooms) {
			return rooms.filter(room => !isChatManagedRoom(room))
		},
		isRoomVisible(room) {
			if (!this.search) return true
			const search = this.search.trim()
			return String(room.id) === search || fuzzysearch(this.search.toLowerCase(), this.$localize(room.name).toLowerCase())
		},
		async ensureConnectedAndFetch() {
			if (this.$store.state.connected) return this.fetchRooms()
			this._unwatchConnected = this.$store.watch(
				state => state.connected,
				(connected) => {
					if (connected) {
						if (this._unwatchConnected) this._unwatchConnected()
						this._unwatchConnected = null
						this.fetchRooms()
					}
				}
			)
		},
		async fetchRooms() {
			try {
				this.error = null
				this.errorCode = null
				const listed = await api.call('room.config.list')
				this.allRooms = listed
				this.rooms = this.visibleRooms(listed)
			} catch (e) {
				this.error = e
				this.errorCode = e?.code || e?.message || String(e)
				console.error(e)
			}
		},
		createRoomWithProvider(provider) {
			this.$router.push({name: 'admin:rooms:new', params: {type: provider.roomTypeId}})
		},
		async onListSort(newList) {
			if (this.search) return
			const previousRooms = [...this.rooms]
			const previousAll = [...this.allRooms]
			const orderedIds = mergeReorderedIds(
				this.allRooms.map(room => room.id),
				newList.map(room => room.id)
			)
			const byId = Object.fromEntries(this.allRooms.map(room => [String(room.id), room]))
			try {
				this.allRooms = orderedIds.map(id => byId[String(id)])
				this.rooms = this.visibleRooms(this.allRooms)
				await api.call('room.config.reorder', orderedIds)
			} catch (e) {
				this.rooms = previousRooms
				this.allRooms = previousAll
				console.error(e)
			}
		},
		getRoomTargetRoute(room) {
			if (!room) return { name: 'admin:rooms:index' }
			const hasVideoSetup = Array.isArray(room.module_config) && room.module_config.length > 0
			if (!hasVideoSetup) {
				return { name: 'admin:rooms:item', params: { roomId: room.id } }
			}
			return { name: 'room:manage', params: { roomId: room.id } }
		}
	}
}
</script>
<style lang="stylus">
@import 'flex-table'

.c-admin-rooms
	display: flex
	flex-direction: column
	min-height: 0
	min-width: 0
	overflow-x: hidden
	background-color: $clr-white
	.ui-page-header
		.title-row
			align-items: center
			.create-room-mobile
				display: none
				flex: none
				margin: 0
				align-items: flex-end
				+below('m')
					display: inline-flex
		.header-filters
			.create-room-desktop
				flex: none
				margin: 0
				align-items: flex-end
				+below('m')
					display: none
			.c-video-provider-dropdown
				flex: none
				margin: 0
				align-items: flex-end

	@css {
		@container admin-content (max-width: 720px) {
			.c-admin-rooms .ui-page-header .create-room-mobile {
				display: inline-flex;
			}
			.c-admin-rooms .ui-page-header .create-room-desktop {
				display: none;
			}
		}
	}
	.rooms-list
		flex-table()
		min-width: 0
		.header, .c-room-list-item
			.drag, .handle
				flex: none
				flex-shrink: 0
				width: 28px
				min-width: 28px
				max-width: 28px
				overflow: visible
				white-space: normal
				text-overflow: clip
				box-sizing: border-box
				padding-left: 4px
				padding-right: 4px
			.name
				flex: 1 1 auto
				min-width: 0
				ellipsis()
			.type, .badge-cell
				flex: 0 0 240px
				width: 240px
				max-width: 240px
				box-sizing: border-box
				display: flex
				align-items: center
				justify-content: flex-end
				text-align: right
				overflow: visible
				white-space: normal
				+below('m')
					flex: 0 0 42%
					width: 42%
					max-width: 42%
		.header .type
			padding-right: 16px
		.table-row
			min-width: 0
			> *
				min-width: 0

.sorting-helper
	height: 48px
	line-height: 48px
	background-color: $clr-white
	box-shadow: 0 4px 16px rgba(0, 0, 0, 0.15)
	cursor: grabbing
	z-index: 200
	> *
		padding: 0 24px
</style>
