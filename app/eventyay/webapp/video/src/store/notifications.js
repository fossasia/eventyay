// TODO handle mobile stuff
import theme from 'theme'
import { renderUrl as renderIdenticonUrl } from 'lib/identicons'
import api from 'lib/api'
import {
	getBrowserNotificationPermission,
	parseLegacyNotificationSettings,
	applyPreferenceBootstrap,
	resetPreferenceConnection as resetPreferenceConnectionState,
	applyPreferenceResponse,
	canImportLegacySettings,
	updateBrowserLocalSettings,
	isPreferenceRequestCurrent,
} from './notificationPreferences'

function readLocalStorage(key) {
	try {
		return localStorage.getItem(key)
	} catch (error) {
		console.error(`Could not read browser setting ${key}.`, error)
		return null
	}
}

function writeLocalStorage(key, value) {
	try {
		localStorage.setItem(key, value)
	} catch (error) {
		console.error(`Could not save browser setting ${key}.`, error)
	}
}

const NOTIFICATION_POLL_INTERVAL = 30000
const NOTIFICATION_POLL_JITTER_MAX = 15000

export default {
	namespaced: true,
	state: {
		permission: getBrowserNotificationPermission(),
		permissionPromptDismissed: !!readLocalStorage('notificationPermissionPromptDismissed'),
		askingPermission: false,
		settings: {notify: true, playSounds: false},
		browserLocalSettings: parseLegacyNotificationSettings(readLocalStorage('notificationSettings')) || {notify: true, playSounds: false},
		accountPreferences: null,
		accountPreferencesResolved: false,
		connectionGeneration: 0,
		legacySettings: parseLegacyNotificationSettings(readLocalStorage('notificationSettings')),
		legacyMigrationDismissed: !!readLocalStorage('notificationSettingsMigrationDismissed'),
		desktopNotifications: [],
		externalPollInterval: null,
		externalPollTimeout: null,
	},
	getters: {
		showNotificationPermissionPrompt(state) {
			return !state.permissionPromptDismissed && state.permission === 'default'
		},
		shouldNotify(state) {
			return state.permission === 'granted' && !!state.settings.notify
		},
		showLegacySettingsImport(state) {
			return canImportLegacySettings(
				state.accountPreferences,
				state.legacySettings,
				state.legacyMigrationDismissed,
			)
		}
	},
	mutations: {
		applyAccountPreferences(state, preferences) {
			applyPreferenceBootstrap(state, preferences)
		},
		resetPreferenceConnection(state) {
			resetPreferenceConnectionState(state)
		},
		applyServerPreferenceResponse(state, {preferences, generation}) {
			applyPreferenceResponse(state, preferences, generation)
		},
		setBrowserLocalSettings(state, settings) {
			updateBrowserLocalSettings(state, settings)
		},
		setLegacyMigrationDismissed(state, value) {
			state.legacyMigrationDismissed = value
		},
		clearLegacySettings(state) {
			state.legacySettings = null
			state.browserLocalSettings = {notify: true, playSounds: false}
		},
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
		// Refresh browser permission and account settings without applying legacy local settings silently.
		pollExternals({state, dispatch}) {
			state.permission = getBrowserNotificationPermission()
			state.permissionPromptDismissed = !!readLocalStorage('notificationPermissionPromptDismissed')
			if (state.accountPreferences?.available) {
				dispatch('refreshAccountPreferences')
			}
		},
		async askForPermission({state, dispatch}) {
			if (state.permission === 'unsupported') return
			state.askingPermission = true
			let permission
			try {
				permission = Notification.requestPermission.length
					? await new Promise((resolve) => Notification.requestPermission(resolve))
					: await Notification.requestPermission()
			} catch (error) {
				console.error('Could not request browser notification permission.', error)
				state.permission = getBrowserNotificationPermission()
				state.askingPermission = false
				return
			}
			state.permission = permission
			state.askingPermission = false
			dispatch('dismissPermissionPrompt')
		},
		dismissPermissionPrompt({state}) {
			state.permissionPromptDismissed = true
			writeLocalStorage('notificationPermissionPromptDismissed', 'true')
		},
		applyAccountPreferences({commit}, preferences) {
			commit('applyAccountPreferences', preferences)
		},
		resetPreferenceConnection({commit}) {
			commit('resetPreferenceConnection')
		},
		async refreshAccountPreferences({state, commit}) {
			if (!state.accountPreferences?.available || api?.socketState !== 'open') return
			const generation = state.connectionGeneration
			try {
				const preferences = await api.call('user.notification_preferences.get', {})
				commit('applyServerPreferenceResponse', {preferences, generation})
			} catch (error) {
				console.error('Could not refresh account desktop notification preferences.', error)
			}
		},
		async importLegacySettings({state, commit}) {
			if (!canImportLegacySettings(
				state.accountPreferences,
				state.legacySettings,
				state.legacyMigrationDismissed,
			)) {
				return false
			}
			const generation = state.connectionGeneration
			try {
				const result = await api.call('user.notification_preferences.import_legacy', {
					enabled: state.legacySettings.notify,
					play_sounds: state.legacySettings.playSounds,
				})
				if (!isPreferenceRequestCurrent(state, generation)) return false
				commit('applyServerPreferenceResponse', {preferences: result.preferences, generation})
				if (result.decision_confirmed) {
					try {
						localStorage.removeItem('notificationSettings')
					} catch (error) {
						console.error('Could not retire imported legacy notification settings.', error)
					}
					commit('clearLegacySettings')
				}
				return Boolean(result.decision_confirmed)
			} catch (error) {
				console.error('Could not import legacy desktop notification preferences.', error)
				return false
			}
		},
		updateBrowserSettings({state, commit}, settings) {
			if (!state.accountPreferencesResolved || state.accountPreferences?.available) return false
			const nextSettings = {
				notify: Boolean(settings.notify),
				playSounds: Boolean(settings.playSounds),
			}
			commit('setBrowserLocalSettings', nextSettings)
			writeLocalStorage('notificationSettings', JSON.stringify(nextSettings))
			return true
		},
		dismissLegacyImport({commit}) {
			commit('setLegacyMigrationDismissed', true)
			writeLocalStorage('notificationSettingsMigrationDismissed', 'true')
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
			// TODO set tag to handle multiple tabs
			const desktopNotification = new Notification(title ?? '', {body, icon, tag})
			if (state.settings.playSounds) {
				const audio = new Audio('/notify.wav')
				audio.play()
			}
			desktopNotification.onclose = () => {
				onClose?.(desktopNotification)
				const index = state.desktopNotifications.indexOf(desktopNotification)
				if (index) state.desktopNotifications.splice(index, 1)
			}
			desktopNotification.onclick = () => {
				window.focus()
				onClick?.(desktopNotification)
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
