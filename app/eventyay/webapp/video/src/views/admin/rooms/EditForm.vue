<template lang="pug">
.c-room-edit-form
	.scroll-wrapper(v-scrollbar.y="")
		.ui-form-body
			.host-only-notice(v-if="!canEdit")
				i.mdi.mdi-lock-outline
				span {{ $t('Room settings are read-only. Only event hosts may modify room configurations.') }}
			.generic-settings
				.room-info-card
					.form-grid
						.field-group.name-field
							label.field-label
								| {{ $t('Name') }}
								span.required-star *
							.input-wrapper
								input.text-input(
									type="text"
									v-model="localizedName"
									:placeholder="$t('e.g. Main Stage')"
									:class="{'has-error': v$.config.name.$error}"
								)
							.field-error(v-if="v$.config.name.$error")
								| {{ v$.config.name.$errors[0]?.$message || $t('Name is required') }}

						.field-group.desc-field
							label.field-label
								| {{ $t('Description') }}
							.input-wrapper
								input.text-input(
									type="text"
									v-model="localizedDescription"
									:placeholder="$t('Optional short description for attendees')"
								)

					.unscheduled-setting-row(v-if="!isChat", :title="unscheduledDisabledTitle", :class="{'is-disabled': config.has_linked_sessions}")
						.setting-text
							.setting-title {{ $t('Unscheduled room') }}
							.setting-desc {{ $t('Hide this room from the event schedule and public session listings.') }}
						.setting-control
							bunt-switch(
								name="is_unscheduled"
								v-model="config.is_unscheduled"
								:disabled="config.has_linked_sessions"
							)

					template(v-if="isChat")
						.force-join-setting-row
							.setting-text
								.setting-title {{ $t('Force join on login') }}
								.setting-desc {{ $t('Automatically join attendees to this chat on login (use for text-based chats only).') }}
							.setting-control
								bunt-switch(name="force_join", v-model="config.force_join")

			component.stage-settings(ref="settings", v-if="inferredType && typeComponents[inferredType.id] && !isProviderDisabled", :is="typeComponents[inferredType.id]", :config="config", :modules="modules", :creating="creating")
			sidebar-addons(
				v-if="!isProviderDisabled && inferredType && (inferredType.id === 'stage' || inferredType.id === 'channel-janus' || inferredType.id === 'channel-zoom' || inferredType.id === 'channel-loungemesh')",
				:config="config",
				:modules="modules",
				:creating="creating"
			)
			.danger-zone(v-if="!creating && canEdit && hasPermission('room:delete')")
				h3 {{ $t('Danger Zone') }}
				template(v-if="config.has_linked_sessions")
					p {{ $t('This room has linked schedules/sessions. Move or delete those sessions before deleting the room.') }}
					bunt-button.btn-delete-room(:disabled="true") {{ $t('Delete') }}
				template(v-else)
					p {{ $t('Deleting this room removes it from the event for attendees and organizers.') }}
					bunt-button.btn-delete-room(v-if="!confirmingDelete", @click="confirmingDelete = true") {{ $t('Delete') }}
					.delete-confirmation(v-else)
						p {{ $t('Please type') }} #[b {{ localizedName }}] {{ $t('to confirm deletion.') }}
						bunt-input(name="deletingRoomName", :label="$t('Room name')", v-model="deletingRoomName", @keypress.enter="deleteRoom")
						.confirmation-actions
							bunt-button.btn-cancel(@click="cancelDelete") {{ $t('Cancel') }}
							bunt-button.btn-delete-room(
								icon="delete",
								:disabled="deletingRoomName !== localizedName",
								@click="deleteRoom",
								:loading="deleting",
								:error-message="deleteError"
							) {{ $t('Delete this room') }}
	.ui-form-actions(v-if="canEdit")
		.errors(v-if="error || validationErrors.length") {{ error || validationErrors.join(', ') }}
		bunt-button.btn-save(@click="save", :loading="saving", :disabled="isSaveDisabled", :error="!!error") {{ creating ? $t('Create') : $t('Save') }}
</template>
<script>
import { markRaw } from 'vue'
import { useVuelidate } from '@vuelidate/core'
import { mapGetters } from 'vuex'
import api from 'lib/api'
import { required } from 'lib/validators'
import ValidationErrorsMixin from 'components/mixins/validation-errors'
import ROOM_TYPES, { inferType, isChatChannel } from 'lib/room-types'
import { filterRoomTypesByPermission } from 'lib/room-type-permissions'
import { MODULE_TYPE_TO_PROVIDER, isVideoProviderDisabled } from 'lib/video-providers'
import Stage from './types-edit/stage'
import ChannelBBB from './types-edit/channel-bbb'
import ChannelJanus from './types-edit/channel-janus'
import ChannelJitsi from './types-edit/channel-jitsi'
import ChannelZoom from './types-edit/channel-zoom'
import ChannelLoungeMesh from './types-edit/channel-loungemesh'
import PageLanding from './types-edit/page-landing'
import SidebarAddons from './types-edit/SidebarAddons'
import {
	cloneLanguageStreamEntries,
	fetchInterpretationLanguageStreams,
	saveInterpretationLanguageStreams,
} from 'lib/interpretation-language-streams'

export default {
	components: { SidebarAddons },
	mixins: [ValidationErrorsMixin],
	provide() {
		return {
			interpretationAdmin: this.interpretationAdmin,
		}
	},
	props: {
		config: {
			type: Object,
			required: true
		},
		creating: {
			type: Boolean,
			default: false
		}
	},
	emits: ['deleted'],
	setup:() => ({v$:useVuelidate()}),
	data() {
		return {
			allRoomTypes: ROOM_TYPES,
			typeComponents: markRaw({
				stage: Stage,
				'page-landing': PageLanding,
				'channel-bbb': ChannelBBB,
				'channel-janus': ChannelJanus,
				'channel-jitsi': ChannelJitsi,
				'channel-zoom': ChannelZoom,
				'channel-loungemesh': ChannelLoungeMesh,
			}),
			saving: false,
			error: null,
			confirmingDelete: false,
			deletingRoomName: '',
			deleting: false,
			deleteError: null,
			interpretationAdmin: {
				usePluginStreams: Boolean(
					(typeof window !== 'undefined' && (window.eventyay?.interpretation?.usePluginStreams ?? window.venueless?.interpretation?.usePluginStreams)) ??
					this.config?.interpretation_use_plugin_streams ??
					false
				),
				languageStreams: [],
				loaded: false,
				loading: false,
				saving: false,
				unsupported: false,
				streamsLoadFailed: false,
				reload: () => this.loadInterpretationLanguageStreams(),
			},
			_loadStreamsSeq: 0,
		}
	},
	async created() {
		if (this.supportsInterpretationStreams) {
			await this.loadInterpretationLanguageStreams()
		}
	},
	computed: {
		...mapGetters(['hasPermission', 'isAdminMode']),
		availableRoomTypes() {
			return filterRoomTypesByPermission(
				this.allRoomTypes,
				this.hasPermission,
				this.isAdminMode,
				this.$store.state.world?.video_providers
			)
		},
		modules() {
			return this.config?.module_config.reduce((acc, module) => {
				acc[module.type] = module
				return acc
			}, {})
		},
		isProviderDisabled() {
			const videoProviders = this.$store.state.world?.video_providers || window.eventyay?.video_providers
			if (!videoProviders) return false
			const modules = this.config?.modules || this.config?.module_config || []
			for (const m of modules) {
				const type = typeof m === 'string' ? m : m?.type
				const providerId = MODULE_TYPE_TO_PROVIDER[type]
				if (providerId && isVideoProviderDisabled(providerId, videoProviders)) {
					return true
				}
			}
			return false
		},
		inferredType() {
			return inferType(this.config)
		},
		supportsInterpretationStreams() {
			return this.inferredType?.id === 'stage'
		},
		isChat() {
			return isChatChannel(this.config)
		},
		unscheduledDisabledTitle() {
			this.$store.state.userLocale
			if (!this.config.has_linked_sessions) return ''
			return this.$t('Room has linked sessions and cannot be marked unscheduled')
		},
		localizedName: {
			get() {
				return this.$localize(this.config.name)
			},
			set(value) {
				this.config.name = value
			}
		},
		localizedDescription: {
			get() {
				return this.$localize(this.config.description)
			},
			set(value) {
				this.config.description = value
			}
		},
		canEdit() {
			return Boolean(this.isAdminMode || this.hasPermission('room:update'))
		},
		isSaveDisabled() {
			if (!this.canEdit) return true
			const usesPluginStreams = Boolean(
				this.interpretationAdmin?.usePluginStreams ||
				this.config?.interpretation_use_plugin_streams
			)
			const streamsPending = Boolean(
				this.supportsInterpretationStreams &&
				!this.creating &&
				usesPluginStreams &&
				this.config?.id &&
				!this.interpretationAdmin?.unsupported &&
				(this.interpretationAdmin?.loading || !this.interpretationAdmin?.loaded)
			)
			const settingsPending = Boolean(
				!this.creating &&
				this.config?.id &&
				this.$refs.settings?.loading
			)
			return streamsPending || settingsPending
		}
	},
	validations() {
		return {
			config: {
				name: {
					required: required(this.$t('name is required'))
				},
			},
		}
	},
	watch: {
		'$store.state.world': {
			handler(newWorld) {
				if (newWorld && this.supportsInterpretationStreams && (!this.interpretationAdmin.loaded || this.interpretationAdmin.streamsLoadFailed)) {
					this.loadInterpretationLanguageStreams()
				}
			}
		},
		'config.id': {
			handler(newId) {
				if (newId && this.supportsInterpretationStreams) {
					this.loadInterpretationLanguageStreams()
				}
			}
		},
		'inferredType.id': {
			handler(newTypeId, oldTypeId) {
				if (newTypeId === 'stage' && oldTypeId !== 'stage' && !this.creating && this.config?.id) {
					this.loadInterpretationLanguageStreams()
				}
			}
		}
	},
	methods: {
		async loadInterpretationLanguageStreams() {
			if (this.creating || !this.config?.id || !this.supportsInterpretationStreams) {
				this.interpretationAdmin.loading = false
				this.interpretationAdmin.streamsLoadFailed = false
				return
			}
			const seq = ++this._loadStreamsSeq
			const targetRoomId = this.config.id
			this.interpretationAdmin.loading = true
			this.interpretationAdmin.loaded = false
			this.interpretationAdmin.streamsLoadFailed = false
			try {
				const data = await fetchInterpretationLanguageStreams(
					this.$store,
					targetRoomId
				)
				if (seq !== this._loadStreamsSeq || targetRoomId !== this.config?.id) return
				if (data && data.unsupported) {
					this.interpretationAdmin.unsupported = true
					this.interpretationAdmin.usePluginStreams = false
					this.interpretationAdmin.languageStreams = []
					this.interpretationAdmin.streamsLoadFailed = false
				} else if (data && data.use_plugin_language_streams !== undefined) {
					this.interpretationAdmin.unsupported = false
					this.interpretationAdmin.usePluginStreams = Boolean(
						data.use_plugin_language_streams
					)
					this.config.interpretation_use_plugin_streams = this.interpretationAdmin.usePluginStreams
					if (this.interpretationAdmin.usePluginStreams) {
						this.interpretationAdmin.languageStreams = cloneLanguageStreamEntries(
							data.language_streams
						)
					}
				}
			} catch (error) {
				if (seq !== this._loadStreamsSeq || targetRoomId !== this.config?.id) return
				console.warn('interpretation language streams unavailable', error)
				this.interpretationAdmin.streamsLoadFailed = true
				const fallbackUseStreams = Boolean(
					this.interpretationAdmin.usePluginStreams ??
					this.config.interpretation_use_plugin_streams ??
					(typeof window !== 'undefined' && (window.eventyay?.interpretation?.usePluginStreams ?? window.venueless?.interpretation?.usePluginStreams)) ??
					false
				)
				this.interpretationAdmin.usePluginStreams = fallbackUseStreams
				this.interpretationAdmin.languageStreams = []
			} finally {
				if (seq === this._loadStreamsSeq && targetRoomId === this.config?.id) {
					this.interpretationAdmin.loading = false
					this.interpretationAdmin.loaded = true
				}
			}
		},
		async save({ openScheduleAfterCreate = false, streamScheduleDraft = null } = {}) {
			this.error = null
			this.v$.$touch()
			if (this.v$.$invalid) return

			if (this.$refs.settings?.validate && !this.$refs.settings.validate()) {
				return
			}

			const roomId = this.config?.id
			const usesPluginStreams = Boolean(
				this.interpretationAdmin?.usePluginStreams ||
				this.config?.interpretation_use_plugin_streams
			)
			if (this.supportsInterpretationStreams && !this.creating && usesPluginStreams && roomId && !this.interpretationAdmin.unsupported) {
				if (this.interpretationAdmin.loading || !this.interpretationAdmin.loaded) {
					this.error = this.$t('Interpretation channels are still loading. Please wait before saving.')
					return
				}
				if (this.interpretationAdmin.streamsLoadFailed) {
					this.error = this.$t('Interpretation channels could not be loaded. Please retry loading channels before saving.')
					return
				}
			}

			this.$refs.settings?.beforeSave?.()
			this.saving = true
			this.interpretationAdmin.saving = true
			try {
				let saveRoomId = roomId
				if (this.creating && !saveRoomId) {
					({ room: saveRoomId } = await this.$store.dispatch('createRoom', {
						name: this.config.name,
						description: this.config.description,
						modules: []
					}))
					this.config.id = saveRoomId
				}
				let moduleConfig = this.config.module_config || []
				if (['channel-bbb', 'channel-jitsi'].includes(this.inferredType?.id)) {
					moduleConfig = moduleConfig.filter(
						m => !['chat.native', 'question', 'poll'].includes(m.type)
					)
				}
				const updated = await api.call('room.config.patch', {
					room: saveRoomId,
					name: this.config.name,
					description: this.config.description,
					picture: this.config.picture,
					force_join: this.config.force_join,
					is_unscheduled: this.config.is_unscheduled,
					module_config: moduleConfig,
				})
				Object.assign(this.config, updated)

				if (openScheduleAfterCreate && streamScheduleDraft) {
					try {
						sessionStorage.setItem(`streamScheduleDraft:${saveRoomId}`, JSON.stringify(streamScheduleDraft))
					} catch (e) {
						console.warn('Failed to store streamScheduleDraft in sessionStorage:', e)
					}
				}

				if (this.$refs.settings?.saveInterpretationConfig) {
					await this.$refs.settings.saveInterpretationConfig(saveRoomId)
				}

				if (this.$refs.settings?.saveStreamSchedules) {
					await this.$refs.settings.saveStreamSchedules(saveRoomId)
				}

				if (
					this.supportsInterpretationStreams &&
					!this.creating &&
					usesPluginStreams &&
					saveRoomId &&
					!this.interpretationAdmin.unsupported
				) {
					await saveInterpretationLanguageStreams(
						this.$store,
						saveRoomId,
						this.interpretationAdmin.languageStreams
					)
					await this.loadInterpretationLanguageStreams()
				}
				this.saving = false
				this.interpretationAdmin.saving = false
				if (this.creating) {
					const routeName = this.isChat ? 'admin:chat:item' : 'admin:rooms:item'
					const query = openScheduleAfterCreate ? { schedule: 'new' } : {}
					this.$router.push({
						name: routeName,
						params: {roomId: saveRoomId},
						query
					})
				}
			} catch (error) {
				console.error(error)
				this.saving = false
				this.interpretationAdmin.saving = false
				this.error = error.message || error
			}
		},
		cancelDelete() {
			this.confirmingDelete = false
			this.deletingRoomName = ''
			this.deleteError = null
		},
		async deleteRoom() {
			if (this.config?.has_linked_sessions) {
				this.deleteError = this.$t('This room has linked schedules/sessions. Move or delete those sessions before deleting the room.')
				return
			}
			if (this.deletingRoomName !== this.localizedName) return
			this.deleteError = null
			this.deleting = true
			try {
				await api.call('room.delete', { room: this.config.id })
				this.$emit('deleted')
			} catch (error) {
				console.error('Failed to delete room: %o', error)
				this.deleteError = error.message || String(error)
			} finally {
				this.deleting = false
			}
		},
		clearOpenStreamScheduleCreateQuery() {
			if (this.$route.query.schedule !== 'new') return
			const query = { ...this.$route.query }
			delete query.schedule
			this.$router.replace({ query })
		},
		createRoomForStreamSchedule(streamScheduleDraft) {
			return this.save({ openScheduleAfterCreate: true, streamScheduleDraft })
		}
	}
}
</script>
<style lang="stylus">
.c-room-edit-form
	flex: auto
	min-height: 0
	height: 100vh
	display: flex
	flex-direction: column
	.scroll-wrapper
		flex: auto
		min-height: 0
		display: flex
		flex-direction: column

	.generic-settings
		margin-bottom: 20px
		.room-info-card
			background: #ffffff
			border: 1px solid $clr-grey-200
			border-radius: 4px
			box-shadow: 0 1px 3px rgba(0, 0, 0, 0.04)
			padding: 16px
			display: flex
			flex-direction: column
			gap: 16px

		.form-grid
			display: grid
			grid-template-columns: minmax(200px, 300px) 1fr
			gap: 16px
			@media (max-width: 640px)
				grid-template-columns: 1fr

		.field-group
			display: flex
			flex-direction: column
			gap: 6px
			.field-label
				font-size: 13px
				font-weight: 500
				color: $clr-grey-700
				.required-star
					color: $clr-danger

		.input-wrapper
			.text-input
				width: 100%
				height: 40px
				padding: 0 12px
				border: 1px solid $clr-grey-300
				border-radius: 4px
				font-size: 14px
				font-family: inherit
				background: #ffffff
				color: $clr-grey-800
				box-sizing: border-box
				outline: none
				transition: border-color 0.15s ease, box-shadow 0.15s ease
				&:focus
					border-color: var(--clr-primary)
					box-shadow: 0 0 0 2px rgba(187, 0, 17, 0.15)
				&.has-error
					border-color: $clr-danger

		.field-error
			font-size: 12px
			color: $clr-danger
			margin-top: 2px

		.unscheduled-setting-row, .force-join-setting-row
			display: flex
			align-items: center
			justify-content: space-between
			padding-top: 14px
			border-top: 1px solid $clr-grey-100
			gap: 16px
			&.is-disabled
				opacity: 0.6
				cursor: not-allowed
			.setting-text
				display: flex
				flex-direction: column
				gap: 2px
				.setting-title
					font-size: 14px
					font-weight: 500
					color: $clr-grey-900
				.setting-desc
					font-size: 13px
					color: $clr-secondary-text-light
					line-height: 18px
			.setting-control
				flex-shrink: 0
				.bunt-switch
					margin: 0

	.host-only-notice
		display: flex
		align-items: center
		gap: 8px
		padding: 12px 16px
		margin-bottom: 16px
		background-color: #fff8e1
		border: 1px solid #ffe082
		border-radius: 6px
		color: #795548
		font-size: 13px
		font-weight: 500
		i
			font-size: 18px
			color: #f57f17
	.danger-zone
		margin-top: 24px
		padding: 16px
		border: 1px solid $clr-danger
		border-radius: 4px
		background-color: rgba($clr-danger, 0.05)
		h3
			margin: 0 0 8px
			font-size: 16px
			font-weight: 600
			color: $clr-danger
		p
			margin: 0 0 12px
			font-size: 13px
			line-height: 18px
		.delete-confirmation
			margin-top: 12px
			padding-top: 12px
			border-top: 1px solid rgba($clr-danger, 0.2)
		.confirmation-actions
			display: flex
			gap: 8px
			margin-top: 12px
		.btn-delete-room
			button-style(color: $clr-danger)
		.btn-cancel
			themed-button-secondary()
</style>
