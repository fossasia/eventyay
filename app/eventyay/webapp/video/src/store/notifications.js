// TODO handle mobile stuff
import theme from 'theme'
import { renderUrl as renderIdenticonUrl } from 'lib/identicons'

import {
	loadSettings,
	notificationsSupported,
	createDesktopNotification,
} from '../../../../static/common/js/desktop-notifications.js'

const NOTIFICATION_POLL_INTERVAL = 30000
const NOTIFICATION_POLL_JITTER_MAX = 15000

export default {
	namespaced: true,
	state: {
		permission: notificationsSupported && Notification.permission,
		permissionPromptDismissed: !!localStorage.notificationPermissionPromptDismissed,
		askingPermission: false,
		settings: loadSettings() || {
			notify: true,
			playSounds: false
		},
		desktopNotifications: [],
		externalPollInterval: null,
		externalPollTimeout: null,
	},
	getters: {
		showNotificationPermissionPrompt(state) {
			return notificationsSupported && !state.permissionPromptDismissed && state.permission === 'default'
		},
		shouldNotify(state) {
			return state.permission === 'granted' && !!state.settings.notify
		}
	},
	mutations: {
		setExternalPollInterval(state, intervalId) {
			state.externalPollInterval = intervalId
		},
		setExternalPollTimeout(state, timeoutId) {
			state.externalPollTimeout = timeoutId
		},
	},
	actions: {
		stopExternalPolling({state, commit}) {
			if (state.externalPollTimeout) {
				clearTimeout(state.externalPollTimeout)
				commit('setExternalPollTimeout', null)
			}
			if (state.externalPollInterval) {
				clearInterval(state.externalPollInterval)
				commit('setExternalPollInterval', null)
			}
		},
		startExternalPolling({commit, dispatch}) {
			dispatch('stopExternalPolling')
			const jitter = Math.random() * NOTIFICATION_POLL_JITTER_MAX
			commit('setExternalPollTimeout', setTimeout(() => {
				commit('setExternalPollTimeout', null)
				dispatch('pollExternalsIfVisible')
				commit('setExternalPollInterval', setInterval(
					() => dispatch('pollExternalsIfVisible'),
					NOTIFICATION_POLL_INTERVAL,
				))
			}, jitter))
		},
		pollExternalsIfVisible({dispatch}) {
			if (document.hidden) {
				return
			}
			dispatch('pollExternals')
		},
		// sets state from browser permission and localStorage
		// TODO prevent switching of settings at app load
		pollExternals({state}) {
			state.permission = notificationsSupported && Notification.permission
			state.permissionPromptDismissed = !!localStorage.notificationPermissionPromptDismissed
			const settings = loadSettings()
			if (settings) {
				state.settings = settings
			}
		},
		async askForPermission({state, dispatch}) {
			if (!notificationsSupported) return
			state.askingPermission = true
			let permission
			// safari only has callback
			try {
				permission = await Notification.requestPermission()
			} catch {
				permission = await new Promise((resolve) => Notification.requestPermission(resolve))
			}
			state.permission = permission
			state.askingPermission = false
			dispatch('dismissPermissionPrompt')
		},
		dismissPermissionPrompt({state}) {
			state.permissionPromptDismissed = true
			localStorage.notificationPermissionPromptDismissed = true
		},
		updateSettings({state}, settings) {
			state.settings = Object.assign({}, state.settings, settings)
			localStorage.notificationSettings = JSON.stringify(state.settings)
		},
		async createDesktopNotification({state, getters}, {title, body, tag, user, icon, onClose, onClick}) {
			if (!getters.shouldNotify || document.hasFocus()) return // don't show desktop notification when we have focus
			if (user) {
				if (user.profile?.avatar?.url) {
					icon = user.profile.avatar.url
				} else {
					const canvas = document.createElement('canvas')
					canvas.height = 192
					canvas.width = 192
					const img = document.createElement('img')
					img.src = renderIdenticonUrl(user, theme.identicons.style)
					const ctx = canvas.getContext('2d')
					await new Promise((resolve) => {
						img.onload = () => {
							ctx.drawImage(img, 0, 0, 192, 192)
							resolve()
						}
					})
					icon = canvas.toDataURL()
				}
			}
			const desktopNotification = createDesktopNotification({title, body, icon, tag, onClick})
			if (!desktopNotification) return
			desktopNotification.onclose = () => {
				onClose?.(desktopNotification)
				const index = state.desktopNotifications.indexOf(desktopNotification)
				if (index) state.desktopNotifications.splice(index, 1)
			}
			state.desktopNotifications.push(desktopNotification)
			return desktopNotification
		},
		closeDesktopNotifications({state}, fn) {
			for (const desktopNotification of state.desktopNotifications) {
				if (fn(desktopNotification)) desktopNotification.close()
			}
			state.desktopNotifications = state.desktopNotifications.filter(n => !fn(n))
		},
		clearDesktopNotifications({state}) {
			for (const desktopNotification of state.desktopNotifications) {
				desktopNotification.close()
			}
			state.desktopNotifications = []
		}
	}
}
