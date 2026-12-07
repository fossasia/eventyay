<template lang="pug">
.c-admin-room
	.error(v-if="error")
		span {{ $t('We could not fetch the current configuration.') }}
		span(v-if="errorCode")  ({{ errorCode }})
		span(v-if="errorCode === 'protocol.denied'")  {{ $t('You likely lack admin permissions.') }}
	template(v-else-if="config")
		.ui-page-header
			h1(v-if="!inferredType", v-html="$emojify(config.name)")
			h1(v-else) {{ roomTypeLabel }} :
				span.room-name(v-html="$emojify(config.name)")
			organiser-module-nav

		.disabled-provider-alert(v-if="isProviderDisabled")
			.alert-icon
				i.fa.fa-exclamation-triangle
			.alert-text
				strong {{ $t('Video Provider Disabled') }}: 
				span(v-if="disabledProviderInfo && disabledProviderInfo.isAttendeeAllowed") {{ $t('This room is configured with {provider}, which has been disabled for organisers by the platform administrator. Organiser controls are unavailable.', { provider: disabledProviderName }) }}
				span(v-else) {{ $t('This room is configured with {provider}, which has been disabled by the platform administrator. The video feature for this room is unavailable.', { provider: disabledProviderName }) }}
		.mystery-room(v-if="!inferredType")
			p {{ $t('This room does not have a video option yet.') }}
			VideoProviderDropdown(:label="$t('Add Video')", variant="action", @select="addVideoProvider")
		edit-form(:config="config", @deleted="roomDeleted")
	.content-pending(v-else-if="!error && $store.state.showConnectionLost")
		connection-lost-prompt(@retry="fetchConfig")
</template>
<script>
import { mapGetters } from 'vuex'
import api from 'lib/api'
import VideoProviderDropdown from 'components/VideoProviderDropdown'
import { getRoomTypeById, inferType, isChatManagedRoom } from 'lib/room-types'
import {
	applyVideoProviderToConfig,
	getAvailableVideoProviders,
	getConfiguredRoomLabel,
	MODULE_TYPE_TO_PROVIDER,
	isVideoProviderDisabled,
} from 'lib/video-providers'
import features from 'features'
import EditForm from './EditForm'
import ConnectionLostPrompt from 'components/ConnectionLostPrompt'
import OrganiserModuleNav from 'components/OrganiserModuleNav'

export default {
	name: 'AdminRoom',
	components: { EditForm, VideoProviderDropdown, ConnectionLostPrompt, OrganiserModuleNav },
	props: {
		roomId: String
	},
	data() {
		return {
			error: null,
			errorCode: null,
			config: null,
			_unwatchConnected: null
		}
	},
	computed: {
		...mapGetters(['hasPermission', 'isAdminMode']),
		inferredType() {
			if (!this.config) return null
			return inferType(this.config)
		},
		roomTypeLabel() {
			const label = getConfiguredRoomLabel(this.inferredType)
			return label ? this.$t(label) : ''
		},
		availableProviders() {
			return getAvailableVideoProviders(
				this.hasPermission,
				this.isAdminMode,
				(flag) => features.enabled(flag),
				this.$store.state.world?.video_providers || window.eventyay?.video_providers
			)
		},
		disabledProviderInfo() {
			if (!this.config) return null
			const videoProviders = this.$store.state.world?.video_providers || window.eventyay?.video_providers
			if (!videoProviders) return null
			const modules = this.config.modules || this.config.module_config || []
			for (const m of modules) {
				const type = typeof m === 'string' ? m : m?.type
				const providerId = MODULE_TYPE_TO_PROVIDER[type]
				if (providerId && isVideoProviderDisabled(providerId, videoProviders)) {
					const names = {
						bbb: 'BigBlueButton',
						zoom: 'Zoom',
						jitsi: 'Jitsi Meet',
						janus: 'Janus WebRTC',
						loungemesh: 'LoungeMesh'
					}
					const prov = videoProviders[providerId]
					const isAttendeeAllowed = prov ? prov.attendee !== false : false
					return {
						id: providerId,
						name: names[providerId] || providerId,
						isAttendeeAllowed
					}
				}
			}
			return null
		},
		isProviderDisabled() {
			return Boolean(this.disabledProviderInfo)
		},
		disabledProviderName() {
			return this.disabledProviderInfo?.name || ''
		}
	},
	watch: {
		roomId: {
			handler() {
				this.config = null
				this.error = null
				this.errorCode = null
				this.ensureConnectedAndFetch()
			}
		}
	},
	async created() {
		await this.ensureConnectedAndFetch()
	},
	beforeUnmount() {
		if (this._unwatchConnected) this._unwatchConnected()
	},
	methods: {
		async ensureConnectedAndFetch() {
			if (this.$store.state.connected) return this.fetchConfig()
			// wait until websocket joined before calling
			this._unwatchConnected = this.$store.watch(
				state => state.connected,
				(connected) => {
					if (connected) {
						if (this._unwatchConnected) this._unwatchConnected()
						this._unwatchConnected = null
						this.fetchConfig()
					}
				}
			)
		},
		async fetchConfig() {
			try {
				this.error = null
				this.errorCode = null
				this.config = await api.call('room.config.get', {room: this.roomId})
				if (isChatManagedRoom(this.config)) {
					this.$router.replace({name: 'admin:chat:item', params: {roomId: this.roomId}})
					return
				}
				await this.applyProviderFromQuery()
			} catch (error) {
				this.error = error
				this.errorCode = error?.code || error?.message || String(error)
				console.error(error)
			}
		},
		async applyProvider(roomTypeId) {
			if (this.inferredType) return
			if (!this.availableProviders.some(provider => provider.roomTypeId === roomTypeId)) return
			const type = getRoomTypeById(roomTypeId)
			if (!type) return
			const previousModuleConfig = this.config.module_config
			applyVideoProviderToConfig(this.config, type)
			try {
				const updated = await api.call('room.config.patch', {
					room: this.config.id,
					module_config: this.config.module_config
				})
				Object.assign(this.config, updated)
			} catch (error) {
				this.config.module_config = previousModuleConfig
				console.error('Failed to apply video provider: %o', error)
			}
		},
		async applyProviderFromQuery() {
			const roomTypeId = this.$route.query.provider
			if (!roomTypeId) return
			await this.applyProvider(roomTypeId)
			if (this.$route.query.provider) {
				const query = { ...this.$route.query }
				delete query.provider
				this.$router.replace({ query })
			}
		},
		addVideoProvider(provider) {
			return this.applyProvider(provider.roomTypeId)
		},
		roomDeleted() {
			this.$router.replace({name: 'admin:rooms:index'})
		}
	}
}
</script>
<style lang="stylus">
.c-admin-room
	display: flex
	flex-direction: column
	background: $clr-white
	min-height: 0
	min-width: 0
	width: 100%
	.bunt-icon-button
		icon-button-style(style: clear)
	.ui-page-header
		background-color: $clr-white
		.bunt-icon-button
			margin-right: 8px
		h1
			flex: auto
			font-size: 30px
			font-weight: 500
			color: #000000
			margin: 0
			line-height: 1.35
			max-width: 100%
			overflow: hidden
			text-overflow: ellipsis
			white-space: nowrap
			padding-top: 0.05em
			padding-bottom: 0.12em
			box-sizing: content-box
			.room-name
				margin-left: 8px
				font-size: inherit
				line-height: inherit
				font-weight: 500
				.emoji
					display: inline-block
					vertical-align: middle
					width: 1.2em
					height: @width
					&.needs-space
						margin-right: 8px
	.mystery-room
		display: flex
		flex-direction: row
		align-items: center
		justify-content: space-between
		gap: 16px
		margin: 8px 44px 16px 44px
		padding: 14px 18px
		background-color: #f8fafc
		border: 1px solid #e2e8f0
		border-radius: 4px
		box-sizing: border-box
		+below('m')
			margin: 8px 16px 16px 16px
			flex-direction: column
			align-items: stretch
			gap: 12px
		p
			margin: 0
			font-size: 14px
			color: #475569
	.disabled-provider-alert
		display: flex
		align-items: center
		gap: 12px
		margin: 8px 44px 16px 44px
		padding: 12px 18px
		background-color: #fef2f2
		border: 1px solid #fecaca
		border-radius: 4px
		color: #991b1b
		font-size: 14px
		line-height: 1.4
		box-sizing: border-box
		+below('m')
			margin: 8px 16px 16px 16px
		.alert-icon
			display: flex
			align-items: center
			justify-content: center
			color: #dc2626
			font-size: 18px
			flex-shrink: 0
		.alert-text
			flex: 1
			min-width: 0
</style>


