<template lang="pug">
.c-notifications(:class="{'has-background-media': hasBackgroundMedia}")
	notification-permission-notification(v-if="showNotificationPermissionPrompt")
	legacy-notification-settings-prompt(v-if="showLegacySettingsImport")
	announcement(v-for="announcement of visibleAnnouncements", :announcement="announcement")
</template>
<script>
// TODO
// - scrolling
import { mapGetters } from 'vuex'
import Announcement from './Announcement'
import NotificationPermissionNotification from './NotificationPermissionNotification'
import LegacyNotificationSettingsPrompt from './LegacyNotificationSettingsPrompt'

export default {
	components: { Announcement, NotificationPermissionNotification, LegacyNotificationSettingsPrompt },
	props: {
		hasBackgroundMedia: Boolean
	},
	data() {
		return {
		}
	},
	computed: {
		...mapGetters('notifications', ['showNotificationPermissionPrompt', 'showLegacySettingsImport']),
		...mapGetters('announcement', ['visibleAnnouncements'])
	},
	created() {},
	mounted() {
		this.$nextTick(() => {
		})
	},
	methods: {}
}
</script>
<style lang="stylus">
.c-notifications
	position: fixed
	top: 51px
	right: 4px
	display: flex
	flex-direction: column
	width: 320px
	z-index: 600
	&.has-background-media
		top: 51px + 480px
	.ui-notification
		card()
		display: flex
		flex-direction: column
		margin: 4px 0
		padding: 8px
		position: relative
		#btn-close
			icon-button-style(style: clear)
			position: absolute
			top: 4px
			right: 4px
</style>
