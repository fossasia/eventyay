<template lang="pug">
prompt.c-profile-greeting-prompt(:allowCancel="true", @close="$emit('close')")
	.content
		.step-display-name(v-if="activeStep === 'displayName'")
			template(v-if="isEditMode")
				h1 {{ $t('Edit profile') }}
				p {{ $t('This name is shown to other attendees of this event, e.g. in chat. You do not need to use your real name.') }}
			template(v-else)
				h1 {{ $t('Hi there!') }}
				p {{ $t('Before you join others in this event, please set up your profile. We will show your name to other attendees if you interact with them, e.g. in a chat. You do not need to use your real name. After this, you can optionally choose a picture.') }}
			bunt-input.display-name(name="displayName", :label="`${$t('Display name')} *`", v-model.trim="profile.display_name", :validation="v$.profile.display_name")
		.step-account-profile(v-else-if="activeStep === 'accountProfile'")
			h1 {{ $t('Hi there!') }}
			p {{ $t('Other attendees see the public profile from your account:') }}
			.account-profile-summary
				avatar(:user="previewUser", :size="48")
				strong {{ user.public_preview?.display_name || profile.display_name }}
			a.account-profile-link(:href="publicProfileUrl") {{ $t('Edit your public profile in account settings') }}
		.step-avatar(v-else-if="activeStep === 'avatar'")
			h1 {{ $t('Choose your look') }}
			p {{ $t('Upload a picture or keep your default avatar.') }}
			change-avatar(ref="step", v-model="profile.avatar", :profile="profile", @blockSave="blockSave = $event")
		.step-visibility(v-else-if="activeStep === 'visibility'")
			h1 {{ $t('Profile visibility') }}
			.visibility-options(role="radiogroup", :aria-label="$t('Profile visibility')")
				label.visibility-option(v-for="option in visibilityOptions", :key="option.value")
					input(type="radio", name="visibility", :value="option.value", v-model="visibility")
					span.visibility-label {{ option.label }}
					span.visibility-help {{ option.help }}
			p.visibility-organizer-note {{ $t('Event organizers can still identify your account for event administration and moderation purposes.') }}
		.step-display-language(v-else-if="activeStep === 'displayLanguage'")
			h2 {{ $t('Interface Language') }}
			p {{ $t('Please select your language. You can change it later in your profile.') }}
			bunt-select#select-interface-language(name="interface-language", v-model="interfaceLanguage", :options="languages", option-value="code", option-label="nativeLabel", :placeholder="$t('Select Language')")
		.actions
			bunt-button#btn-back(v-if="previousStep", @click="activeStep = previousStep") {{ $t('back') }}
			bunt-button#btn-continue(v-if="nextStep", :class="{invalid: v$.$invalid && v$.$dirty}", :disabled="blockSave || v$.$invalid && v$.$dirty", :loading="processingStep", :key="activeStep", @click="toNextStep") {{ $t('continue') }}
			bunt-button#btn-finish(v-else, :class="{invalid: v$.$invalid && v$.$dirty}", :loading="saving", :disabled="blockSave || v$.$invalid && v$.$dirty", @click="update") {{ isEditMode ? $t('save') : $t('finish') }}
</template>
<script>
import { useVuelidate } from '@vuelidate/core'
import { mapState } from 'vuex'
import { required } from 'lib/validators'
import { ACCOUNT_PUBLIC_PROFILE_PATH, platformUrl } from 'lib/urls'
import config from 'config'
import { resolveLanguageOptions, resolveCurrentLanguage } from 'locales'
import Avatar from 'components/Avatar'
import Prompt from 'components/Prompt'
import ChangeAvatar from './ChangeAvatar'

const VISIBILITY_VALUES = ['public', 'anonymous', 'private']

export default {
	components: { Avatar, Prompt, ChangeAvatar },
	props: {
		// 'greeting' on first visit, 'edit' when a ticket-only attendee opens Edit profile.
		mode: {
			type: String,
			default: 'greeting'
		}
	},
	emits: ['close'],
	setup:() => ({v$:useVuelidate()}),
	data() {
		return {
			activeStep: null,
			profile: null,
			visibility: null,
			processingStep: false,
			blockSave: false,
			saving: false,
			interfaceLanguage: null,
		}
	},
	validations() {
		if (!this.profile || this.usesAccountProfile) return {}
		return {
			profile: {
				display_name: {
					required: required(this.$t('Display name cannot be empty'))
				}
			}
		}
	},
	computed: {
		...mapState(['user', 'world']),
		isEditMode() {
			return this.mode === 'edit'
		},
		// Linked accounts already chose a name and photo on the account page.
		usesAccountProfile() {
			return !this.isEditMode && Boolean(this.user?.has_account && this.user?.profile?.display_name)
		},
		steps() {
			if (this.isEditMode) return ['displayName', 'avatar', 'visibility']
			if (this.usesAccountProfile) return ['accountProfile', 'displayLanguage']
			return ['displayName', 'displayLanguage', 'avatar']
		},
		previousStep() {
			return this.steps[this.steps.indexOf(this.activeStep) - 1]
		},
		nextStep() {
			return this.steps[this.steps.indexOf(this.activeStep) + 1]
		},
		languages() {
			const options = resolveLanguageOptions(config.locales)
			return options.length ? options : null
		},
		publicProfileUrl() {
			return platformUrl(ACCOUNT_PUBLIC_PROFILE_PATH, config.basePath)
		},
		previewUser() {
			if (!this.user?.public_preview) return this.user
			return Object.assign({}, this.user, {profile: this.user.public_preview})
		},
		currentVisibility() {
			const explicit = this.user?.visibility
			if (VISIBILITY_VALUES.includes(explicit)) return explicit
			const stored = this.user?.profile?.video_public_visibility
			if (VISIBILITY_VALUES.includes(stored)) return stored
			return this.user?.show_publicly ? 'public' : 'private'
		},
		visibilityOptions() {
			return [
				{value: 'public', label: this.$t('Public profile'), help: this.$t('Display your public profile information to other participants.')},
				{value: 'anonymous', label: this.$t('Anonymous'), help: this.$t('Participate without displaying your name, photo or other identifying profile information publicly.')},
				{value: 'private', label: this.$t('Private'), help: this.$t('Do not appear in attendee lists. Your name and photo are still shown next to your own contributions, such as chat messages.')}
			]
		}
	},
	watch: {
		languages: {
			handler(langs) {
				if (!this.interfaceLanguage && langs?.length) {
					this.interfaceLanguage = this.resolveInitialLanguage()
				}
			},
			immediate: true
		}
	},
	async created() {
		this.activeStep = this.steps[0]
		this.interfaceLanguage = this.resolveInitialLanguage()
		this.visibility = this.currentVisibility
		// Determine default display name:
		// 1. Use existing saved display_name if available (even if empty string)
		// 2. Otherwise, use wikimedia_username if available
		// 3. Otherwise, leave empty
		let defaultDisplayName = ''
		if (this.user.profile?.display_name != null) {
			defaultDisplayName = this.user.profile.display_name
		} else if (this.user.wikimedia_username) {
			defaultDisplayName = this.user.wikimedia_username
		}

		// Build profile object, preserving computed display_name
		this.profile = {
			greeted: true,
			avatar: this.user.profile?.avatar || {
				identicon: this.user.id
			},
			fields: this.user.profile?.fields || {},
			...this.user.profile,
			display_name: defaultDisplayName
		}
	},
	methods: {
		resolveInitialLanguage() {
			return resolveCurrentLanguage(
				this.languages,
				this.$store?.state?.userLocale || this.$i18n?.language || this.$i18n?.resolvedLanguage || config.defaultLocale || config.locale || 'en'
			)
		},
		async toNextStep() {
			this.v$.$touch()
			if (this.v$.$invalid) return
			if (this.$refs.step?.update) {
				this.processingStep = true
				await this.$refs.step.update()
				this.processingStep = false
				if (this.blockSave) return
			}
			this.activeStep = this.nextStep
		},
		async update() {
			this.v$.$touch()
			if (this.v$.$invalid) {
				if (this.v$.profile?.display_name?.$invalid) this.activeStep = 'displayName'
				return
			}
			this.saving = true
			try {
				if (this.$refs.step?.update) {
					await this.$refs.step.update()
				}
				const changingVisibility = this.isEditMode && this.visibility !== this.currentVisibility
				// Apply Anonymous masking before publishing edited identifying fields.
				if (changingVisibility && this.visibility === 'anonymous') {
					await this.$store.dispatch('setProfileVisibility', this.visibility)
				}
				await this.$store.dispatch('updateUser', {profile: this.profile})
				if (changingVisibility && this.visibility !== 'anonymous') {
					await this.$store.dispatch('setProfileVisibility', this.visibility)
				}
				if (!this.isEditMode && this.interfaceLanguage) {
					await this.$store.dispatch('updateUserLocale', this.interfaceLanguage)
				}
			} finally {
				this.saving = false
			}
			this.profile.greeted = true // override even if explicitly set to false by server
			const worldKey = this.world?.id || this.world?.slug
			const userKey = this.user?.id
			if (worldKey && userKey && typeof localStorage !== 'undefined') {
				try {
					localStorage.setItem(`eventyay_video_greeted_${worldKey}_${userKey}`, 'true')
				} catch (err) {
					console.warn('Failed to store greeting marker in localStorage:', err)
				}
			}
			this.$emit('close')
		}
	}
}
</script>
<style lang="stylus">
.c-profile-greeting-prompt
	.content
		flex: auto
		display: flex
		flex-direction: column
		align-items: center
		position: relative
		padding: 16px
		min-height: 0
		h1
			margin: 8px 0
			text-align: center
		p
			margin: 0 0 8px 0
			width: 360px
			white-space: pre-wrap
		.step-display-name, .step-avatar, .step-display-language, .step-account-profile, .step-visibility
			display: flex
			flex-direction: column
			align-items: center
			flex: 1 1 auto
			min-height: 0
			overflow-y: auto
			width: 100%
		.account-profile-summary
			display: flex
			align-items: center
			gap: 12px
			margin: 8px 0 16px
		.visibility-options
			display: flex
			flex-direction: column
			gap: 12px
			width: 360px
		.visibility-option
			display: grid
			grid-template-columns: auto 1fr
			column-gap: 8px
			cursor: pointer
			input
				grid-row: span 2
				align-self: start
				margin-top: 3px
			.visibility-label
				font-weight: 500
			.visibility-help
				color: $clr-secondary-text-light
				font-size: 13px
		.visibility-organizer-note
			margin-top: 16px
			color: $clr-secondary-text-light
			font-size: 13px
		.display-name
			max-width: 280px
			margin-top: 16px
		.actions
			margin-top: 32px
			align-self: stretch
			display: flex
			justify-content: flex-end
			flex-shrink: 0
		#btn-back
			themed-button-secondary()
			margin-right: 8px
		#btn-continue, #btn-finish
			themed-button-primary()
			&.invalid
				button-style(color: $clr-danger)
		+below('m')
			p, .visibility-options
				width: auto
</style>
