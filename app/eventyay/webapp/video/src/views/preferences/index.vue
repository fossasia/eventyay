<template lang="pug">
.v-preferences
	.ui-page-header
		bunt-icon-button.btn-back(@click="onBack", :tooltip="$t('Back to Overview')", tooltip-placement="bottom-start", :tooltip-fixed="true") arrow-left
		h1 {{ $t('Event preferences') }}
	scrollbars(y)
		.inputs
			template(v-if="languages")
				h2 {{ $t('Interface Language') }}
				bunt-select#select-interface-language(name="interface-language", v-model="interfaceLanguage", :options="languages", option-value="code", option-label="nativeLabel", :placeholder="$t('Select Language')")
			h2 {{ $t('Desktop Notifications') }}
			p {{ $t('Get desktop notifications for direct messages, contact requests and more while the event is running in the background.') }}
			bunt-button#btn-enable-desktop-notifications(v-if="notificationPermission === 'default'", icon="bell", @click="$store.dispatch('notifications/askForPermission')") {{ $t('Enable desktop notifications') }}
			.notification-permission-denied(v-else-if="notificationPermission === 'denied'") {{ $t('Desktop notifications are blocked for this site. Please change the setting in your browser.') }}
			template(v-else)
				bunt-switch(name="notificationSettings.notify", :label="$t('Enable desktop notifications')", v-model="notificationSettings.notify")
				bunt-switch(name="notificationSettings.playSounds", :label="$t('Play a sound for notifications')", v-model="notificationSettings.playSounds")
			h2 {{ $t('Stream Autoplay') }}
			p {{ $t('By default, livestreams start playing automatically when you enter a stage. Disable autoplay when you attend this event physically and want to use stage features without watching the livestream.') }}
			bunt-switch(name="autoplay", v-model="autoplay", :label="$t('Autoplay streams')")
	.ui-form-actions
		bunt-button#btn-save(:loading="saving", @click="save") {{ $t('save') }}
</template>
<script>
import { mapState } from 'vuex'
import { cloneDeep } from 'lodash'
import config from 'config'
import { resolveLanguageOptions, resolveCurrentLanguage } from 'locales'

export default {
	data() {
		return {
			interfaceLanguage: null,
			notificationSettings: cloneDeep(this.$store.state.notifications.settings),
			autoplay: true,
			saving: false
		}
	},
	computed: {
		...mapState('notifications', {
			notificationPermission: 'permission'
		}),
		languages() {
			const options = resolveLanguageOptions(config.locales)
			return options.length ? options : null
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
	created() {
		this.autoplay = this.$store.getters.autoplay
		this.interfaceLanguage = this.resolveInitialLanguage()
	},
	methods: {
		resolveInitialLanguage() {
			return resolveCurrentLanguage(
				this.languages,
				this.$store?.state?.userLocale || this.$i18n?.language || this.$i18n?.resolvedLanguage || config.defaultLocale || config.locale || 'en'
			)
		},
		async save() {
			this.saving = true
			this.$store.dispatch('notifications/updateSettings', this.notificationSettings)
			this.$store.dispatch('setAutoplay', this.autoplay)
			this.$store.dispatch('schedule/setCurrentLanguage', this.interfaceLanguage)
			try {
				await this.$store.dispatch('updateUserLocale', this.interfaceLanguage)
			} catch (error) {
				console.error(error)
			}
			this.saving = false
		},
		onBack() {
			if (window.history.state && window.history.state.back) {
				this.$router.back()
			} else if (window.eventyay?.isOrganizerArea) {
				this.$router.replace({ name: 'organizer' })
			} else {
				this.$router.replace({ name: 'about' })
			}
		}
	}
}
</script>
<style lang="stylus">
.v-preferences
	background-color: $clr-white
	display: flex
	flex-direction: column
	flex: auto
	min-height: 0
	.scroll-content
		padding: 16px 32px
	h1
		margin: 0
	h2
		font-size: 20px
		font-weight: 500
		border-bottom: border-separator()
	.scroll-content .inputs
		width: 420px
		display: flex
		flex-direction: column
	#btn-enable-desktop-notifications
		themed-button-secondary()
	.notification-permission-denied
		background-color: $clr-red-a700
		color: $clr-primary-text-dark
		border-radius: 4px
		padding: 16px
		font-weight: 500
	#btn-save
		themed-button-primary()
	+below('s')
		.inputs
			width: auto
</style>
