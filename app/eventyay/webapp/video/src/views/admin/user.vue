<template lang="pug">
.c-admin-user
	template(v-if="user")
		.ui-page-header
			h1 {{ $t('User') }} {{ (user.profile && user.profile.display_name) || user.id }}
			organiser-module-nav
		scrollbars.user-info(y)
			.user-panel
				.panel-toolbar
					.avatar-wrapper
						avatar(:user="user", :size="72")
						.avatar-meta
							h2.display-title {{ (user.profile && user.profile.display_name) || user.id }}
							p.user-id {{ $t('ID') }}: {{ user.id }}
					.panel-actions
						template(v-if="user.id !== ownUser.id && hasPermission('world:users.manage') && !user.deleted")
							bunt-button.btn-delete(@click="userAction = 'delete'") {{ $t('Delete') }}
							bunt-button.btn-ban(v-if="user.moderation_state !== 'banned'", @click="userAction = 'ban'") {{ $t('Ban') }}
							bunt-button.btn-silence(v-if="!user.moderation_state", @click="userAction = 'silence'") {{ $t('Silence') }}
							bunt-button.btn-reactivate(v-if="user.moderation_state", @click="userAction = 'reactivate'")
								| {{ user.moderation_state === 'banned' ? $t('Unban') : $t('Unsilence') }}
						template(v-if="user.id !== ownUser.id && hasPermission('world:chat.direct') && liveFeatures.direct_messaging && !user.deleted")
							bunt-button.btn-dm(@click="openDM") {{ $t('Message') }}
							bunt-button.btn-call(@click="startCall") {{ $t('Call') }}
						bunt-button#btn-change-avatar(v-if="edit", @click="showChangeAvatar = true") {{ $t('change avatar') }}
						bunt-button#btn-save(v-if="edit", :disabled="v$.$invalid && v$.$dirty", :loading="saving", @click="save") {{ $t('Save') }}
						bunt-button#btn-cancel-edit(v-if="edit", :disabled="saving || savingAvatar", @click="cancelEdit") {{ $t('Cancel') }}
						bunt-button#btn-edit(v-if="!user.deleted && !edit", @click="edit=true") {{ $t('Edit') }}
				.user-fields
					bunt-input.display-name(v-if="edit", name="displayName", :label="$t('Display name')", v-model.trim="user.profile.display_name", :validation="v$.user.profile.display_name", :disabled="saving || savingAvatar")
					.field-row(v-else)
						.field-label {{ $t('Display name') }}
						.field-value {{ (user.profile && user.profile.display_name) || '–' }}
					.field-row(v-if="user.account_name && user.account_name !== (user.profile && user.profile.display_name)")
						.field-label {{ $t('Account name') }}
						.field-value {{ user.account_name }}
					.field-row
						.field-label {{ $t('Login UID (JWT uid)') }}
						.field-value {{ user.token_id || '–' }}
					.field-row
						.field-label {{ $t('Email') }}
						.field-value {{ user.email || '–' }}
					.field-row
						.field-label {{ $t('Wikimedia / Wikimania username') }}
						.field-value {{ user.wikimedia_username || '–' }}
					.field-row
						.field-label {{ $t('Order code') }}
						.field-value {{ user.order_code || '–' }}
					.field-row
						.field-label {{ $t('Ticket code (position secret)') }}
						.field-value {{ user.ticket_code || '–' }}
					.field-row
						.field-label {{ $t('Moderation state') }}
						.field-value {{ user.moderation_state || '–' }}
	transition(name="prompt")
		user-action-prompt(v-if="userAction", :action="userAction", :user="user", :closeDelay="0", @close="completedUserAction")
	transition(name="prompt")
		prompt.change-avatar-prompt(v-if="showChangeAvatar", @close="showChangeAvatar = false")
			.content
				change-avatar(ref="avatar", v-model="user.profile.avatar", :profile="user.profile", @blockSave="blockSave = $event")
				.actions
					bunt-button#btn-cancel(@click="showChangeAvatar = false") {{ $t('cancel') }}
					bunt-button#btn-upload(:loading="savingAvatar", :disabled="blockSave", @click="uploadAvatar") {{ $t('save') }}
</template>
<script>
import { useVuelidate } from '@vuelidate/core'
import { mapState, mapGetters } from 'vuex'
import api from 'lib/api'
import Avatar from 'components/Avatar'
import Prompt from 'components/Prompt'
import ChangeAvatar from 'components/profile/ChangeAvatar'
import UserActionPrompt from 'components/UserActionPrompt'
import OrganiserModuleNav from 'components/OrganiserModuleNav'
import { required } from 'lib/validators'

export default {
	components: { Avatar, Prompt, UserActionPrompt, ChangeAvatar, OrganiserModuleNav },
	props: {
		userId: String
	},
	setup: () => ({ v$: useVuelidate() }),
	data() {
		return {
			user: null,
			originalDisplayName: null,
			userAction: null,
			showChangeAvatar: false,
			savingAvatar: false,
			blockSave: false,
			saving: false,
			edit: false,
			_unwatchConnected: null,
			_isUnmounted: false
		}
	},
	validations() {
		return {
			user: {
				profile: {
					display_name: {
						required: required(this.$t('Display name cannot be empty'))
					}
				}
			}
		}
	},
	computed: {
		...mapState({
			ownUser: 'user',
			world: 'world'
		}),
		...mapGetters(['hasPermission']),
		liveFeatures() {
			return Object.assign({
				chat_rooms: false,
				kiosks: false,
				direct_messaging: false,
				announcements: false
			}, this.world?.live_features || window.eventyay?.liveFeatures || {})
		},
	},
	async created() {
		await this.reloadUser()
		if (!this.user) {
			this.watchConnectedForLoad()
		}
	},
	beforeUnmount() {
		this._isUnmounted = true
		this.clearConnectedWatcher()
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
					if (connected && !this.user) {
						this.reloadUser()
					}
				}
			)
		},
		async reloadUser() {
			if (this._isUnmounted) return
			try {
				this.user = await api.call('user.fetch', { id: this.userId })
				this.originalDisplayName = this.user?.profile?.display_name || null
				this.clearConnectedWatcher()
			} catch (error) {
				if (this._isUnmounted) return
				console.error('Failed to load user', error)
			}
		},
		async openDM() {
			await this.$store.dispatch('chat/openDirectMessage', { users: [this.user] })
		},
		async startCall() {
			const channel = await this.$store.dispatch('chat/openDirectMessage', { users: [this.user] })
			await this.$store.dispatch('chat/startCall', { channel })
		},
		async completedUserAction() {
			this.userAction = null
			this.user = await api.call('user.fetch', { id: this.userId })
			this.originalDisplayName = this.user?.profile?.display_name || null
		},
		cancelEdit() {
			if (this.user?.profile) {
				this.user.profile.display_name = this.originalDisplayName
			}
			this.edit = false
			this.v$.$reset()
		},
		async uploadAvatar() {
			this.savingAvatar = true
			await this.$refs.avatar.update()
			await this.$store.dispatch('adminUpdateUser', { profile: Object.assign({}, this.user.profile, { avatar: this.user.profile.avatar }), id: this.user.id })
			this.showChangeAvatar = false
			this.savingAvatar = false
			this.edit = false
			this.originalDisplayName = this.user?.profile?.display_name || null
		},
		async save() {
			this.v$.$touch()
			if (this.v$.$invalid) return
			const submittedName = this.user?.profile?.display_name || null
			this.saving = true
			try {
				await this.$store.dispatch('adminUpdateUser', { profile: this.user.profile, id: this.user.id })
				this.originalDisplayName = submittedName
				this.edit = false
			} finally {
				this.saving = false
			}
		}
	}
}
</script>
<style lang="stylus">
.c-admin-user
	background-color: #ffffff
	display: flex
	flex-direction: column
	min-height: 0
	min-width: 0

	.ui-page-header
		background-color: #ffffff

	.user-info
		background-color: #ffffff
		.scroll-content
			background-color: #ffffff

		.user-panel
			display: flex
			flex-direction: column
			margin: 0 44px 32px 44px
			max-width: 860px
			box-sizing: border-box
			background-color: #ffffff
			border: 1px solid #e7e7e7
			+below('m')
				margin: 0 15px 16px 15px
				max-width: 100%

		.panel-toolbar
			display: flex
			align-items: flex-start
			justify-content: space-between
			gap: 16px
			padding: 20px 24px
			border-bottom: 1px solid #e7e7e7
			background-color: #fafafa
			flex-wrap: wrap
			+below('m')
				padding: 16px

		.avatar-wrapper
			display: flex
			align-items: center
			gap: 14px
			min-width: 0
			.avatar-meta
				display: flex
				flex-direction: column
				gap: 2px
				min-width: 0
				.display-title
					margin: 0
					font-size: 20px
					font-weight: 500
					color: #1e293b
					line-height: 1.25
				.user-id
					margin: 0
					font-size: 13px
					color: #64748b

		.panel-actions
			display: flex
			flex-wrap: wrap
			align-items: center
			justify-content: flex-end
			gap: 8px
			margin-left: auto
			min-width: 0
			+below('m')
				flex: 1 1 100%
				width: 100%
				margin-left: 0
				justify-content: flex-start

			.bunt-button
				border-radius: 0
				min-height: 34px
				padding: 6px 12px
				font-size: 14px
				+below('m')
					flex: 1 1 auto
					min-width: calc(50% - 8px)
					justify-content: center


			.btn-dm.bunt-button, .btn-call.bunt-button, #btn-cancel-edit.bunt-button, #btn-change-avatar.bunt-button
				button-style(style: clear)
				border: 1px solid #cccccc
				color: #333333
				background-color: #ffffff
				&:hover
					background-color: #e6e6e6

			.btn-reactivate
				button-style(color: $clr-success)

			.btn-ban, .btn-delete
				button-style(color: $clr-danger)

			.btn-silence
				button-style(color: $clr-deep-orange)

			#btn-save
				themed-button-primary()
				border: none

			#btn-edit.bunt-button
				border: 1px solid var(--color-primary-hover, #1a69a4)
				background-color: #ffffff
				color: var(--color-primary, #2185d0)
				&:hover
					background-color: var(--color-primary, #2185d0)
					color: #ffffff

		.user-fields
			display: flex
			flex-direction: column
			gap: 0
			padding: 8px 24px 16px 24px
			+below('m')
				padding: 8px 16px 12px 16px
			.display-name
				margin: 12px 0
			.field-row
				display: grid
				grid-template-columns: minmax(160px, 220px) 1fr
				gap: 16px
				align-items: baseline
				padding: 12px 0
				border-bottom: 1px solid #eeeeee
				&:last-child
					border-bottom: none
				.field-label
					font-size: 13px
					font-weight: 600
					color: #555555
				.field-value
					font-size: 14px
					color: #333333
					word-break: break-word
				+below('m')
					grid-template-columns: 1fr
					gap: 4px

	.change-avatar-prompt
		.content
			display: flex
			flex-direction: column
			padding: 48px 32px 32px
			min-height: 0
		.actions
			margin-top: 32px
			align-self: stretch
			display: flex
			justify-content: flex-end
			flex-shrink: 0
		#btn-cancel
			themed-button-secondary()
			margin-right: 8px
		#btn-upload
			themed-button-primary()
</style>
