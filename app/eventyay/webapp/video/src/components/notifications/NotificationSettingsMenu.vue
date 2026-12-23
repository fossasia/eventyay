<template lang="pug">
.language-menu.c-notification-settings-menu(v-if="supported", ref="menuEl")
	button.language-toggle(
		type="button"
		:aria-label="$t('Desktop Notifications')"
		:aria-expanded="String(open)"
		aria-haspopup="menu"
		:class="{open}"
		@click.stop="open = !open"
	)
		i.fa(:class="enabled ? 'fa-bell' : 'fa-bell-slash'", aria-hidden="true")
		i.fa.fa-caret-down(aria-hidden="true")
	transition(name="dropdown-reveal")
		.language-dropdown.notification-settings-dropdown(v-if="open", role="menu", @click.stop)
			p.notification-settings-hint {{ $t('Get desktop notifications for direct messages, contact requests and more while the event is running in the background.') }}
			button.language-option(v-if="permission === 'default'", type="button", role="menuitem", @click="askForPermission")
				i.fa.fa-bell(aria-hidden="true")
				span {{ $t('Enable desktop notifications') }}
			p.notification-permission-denied(v-else-if="permission === 'denied'") {{ $t('Desktop notifications are blocked for this site. Please change the setting in your browser.') }}
			template(v-else)
				button.language-option(type="button", role="menuitemcheckbox", :aria-checked="String(settings.notify)", @click="toggle('notify')")
					i.fa(:class="settings.notify ? 'fa-check-square-o' : 'fa-square-o'", aria-hidden="true")
					span {{ $t('Enable desktop notifications') }}
				button.language-option(type="button", role="menuitemcheckbox", :aria-checked="String(settings.playSounds)", @click="toggle('playSounds')")
					i.fa(:class="settings.playSounds ? 'fa-check-square-o' : 'fa-square-o'", aria-hidden="true")
					span {{ $t('Play a sound for notifications') }}
</template>
<script setup>
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useStore } from 'vuex'

const store = useStore()
const open = ref(false)
const menuEl = ref(null)

// Mobile Safari has no Notification API, so there is nothing to configure.
const supported = typeof Notification !== 'undefined'
const permission = computed(() => store.state.notifications.permission)
const settings = computed(() => store.state.notifications.settings)
const enabled = computed(() => store.getters['notifications/shouldNotify'])

function askForPermission() {
	store.dispatch('notifications/askForPermission')
}

function toggle(key) {
	store.dispatch('notifications/updateSettings', {[key]: !settings.value[key]})
}

function onDocumentClick(event) {
	if (open.value && menuEl.value && !menuEl.value.contains(event.target)) open.value = false
}

function onKeydown(event) {
	if (event.key === 'Escape') open.value = false
}

onMounted(() => {
	document.addEventListener('click', onDocumentClick)
	document.addEventListener('keydown', onKeydown)
})

onBeforeUnmount(() => {
	document.removeEventListener('click', onDocumentClick)
	document.removeEventListener('keydown', onKeydown)
})
</script>
<style lang="stylus">
.c-notification-settings-menu
	.notification-settings-dropdown
		width: 300px
		white-space: normal
	.notification-settings-hint, .notification-permission-denied
		margin: 0
		padding: 10px 18px
		font-size: 13px
		line-height: 1.4
		color: #6c757d
		white-space: normal
	.notification-permission-denied
		color: $clr-red-a700
	.language-option
		gap: 8px
		white-space: normal
</style>
