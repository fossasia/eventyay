<template lang="pug">
.c-notification-permission-notification.ui-notification(role="status", aria-live="polite")
	h1 {{ $t('Import desktop notification settings?') }}
	p {{ $t('This browser has desktop notification settings from before Eventyay added account-wide preferences. Import them into your account?') }}
	.actions
		bunt-button#btn-import-notification-settings(:loading="importing", @click="importSettings") {{ $t('Import settings') }}
		bunt-button#btn-keep-account-notification-settings(@click="keepAccountSettings") {{ $t('Keep account settings') }}
	p.error(v-if="error") {{ $t('Could not save notification settings. Please try again.') }}
</template>
<script>
export default {
	data() {
		return {importing: false, error: false}
	},
	methods: {
		async importSettings() {
			this.importing = true
			this.error = !(await this.$store.dispatch('notifications/importLegacySettings'))
			this.importing = false
		},
		keepAccountSettings() {
			this.$store.dispatch('notifications/dismissLegacyImport')
		}
	}
}
</script>
