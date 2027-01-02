// TODO handle mobile stuff
import config from 'config'
import theme from 'theme'
import { renderUrl as renderIdenticonUrl } from 'lib/identicons'

const DEFAULT_SETTINGS = () => ({
	notify: true,
	playSounds: false
})

const normalizeSettings = function(settings) {
	if (!settings || typeof settings !== 'object') return null
	return {
		notify: typeof settings.notify === 'boolean' ? settings.notify : true,
		playSounds: typeof settings.playSounds === 'boolean' ? settings.playSounds : false
	}
}

const BROWSER_STORAGE_KEY = 'notificationSettings'
let accountScope = (typeof window !== 'undefined' && window.eventyay?.notificationScope) || ''

const storageKey = function() {
	return accountScope ? `${BROWSER_STORAGE_KEY}:${accountScope}` : BROWSER_STORAGE_KEY
}

const readStoredSettings = function(key = storageKey()) {
	try {
		const raw = localStorage.getItem(key)
		if (!raw) return null
		return normalizeSettings(JSON.parse(raw))
	} catch (error) {
		console.error('Could not load desktop notification settings.', error)
		return null
	}
}

const writeStoredSettings = function(settings) {
	try {
		localStorage.setItem(storageKey(), JSON.stringify(settings))
		return true
	} catch (error) {
		console.error('Could not save desktop notification settings.', error)
		return false
	}
}

const storedSettingsMatch = function(left, right) {
	return !!left && !!right && left.notify === right.notify && left.playSounds === right.playSounds
}

const accountSettings = function() {
	return normalizeSettings(
		(typeof window !== 'undefined' && window.eventyay?.notificationSettings) || null
	)
}

// The shared browser key is only a fallback for accounts without saved settings.
const readFallbackSettings = function() {
	return readStoredSettings() || (accountScope ? readStoredSettings(BROWSER_STORAGE_KEY) : null)
}

const loadSettings = function() {
	return accountSettings() || readFallbackSettings()
}

const isPermissionPromptDismissed = function() {
	try {
		return !!localStorage.getItem('notificationPermissionPromptDismissed')
	} catch (error) {
		console.error('Could not read notification prompt state.', error)
		return false
	}
}

const resolveNotificationSoundUrl = function() {
	const injectedBase = (typeof window !== 'undefined' && (window.eventyay?.basePath || window.venueless?.basePath)) || ''
	if (!injectedBase) {
		const fallback = (typeof config !== 'undefined' && config?.basePath) || ''
		if (!fallback || fallback === '/' || fallback === '/video') return '/notify.wav'
		return `${String(fallback).replace(/\/+$/, '')}/notify.wav`
	}
	if (injectedBase === '/') return '/notify.wav'
	return `${String(injectedBase).replace(/\/+$/, '')}/notify.wav`
}

const iconFromIdenticon = function(user) {
	return new Promise((resolve) => {
		let settled = false
		const done = (value) => {
			if (settled) return
			settled = true
			resolve(value)
		}
		try {
			const canvas = document.createElement('canvas')
			canvas.height = 192
			canvas.width = 192
			const img = document.createElement('img')
			const ctx = canvas.getContext('2d')
			img.onload = () => {
				try {
					ctx.drawImage(img, 0, 0, 192, 192)
					done(canvas.toDataURL())
				} catch (error) {
					console.error('Could not draw notification icon.', error)
					done(undefined)
				}
			}
			img.onerror = () => {
				console.error('Could not load notification icon.')
				done(undefined)
			}
			img.src = renderIdenticonUrl(user, theme.identicons.style)
			if (img.complete) {
				if (img.naturalWidth) img.onload()
				else img.onerror()
			}
		} catch (error) {
			console.error('Could not prepare notification icon.', error)
			done(undefined)
		}
	})
}

const notificationsSupported = typeof Notification !== 'undefined' // false on mobile safari
const NOTIFICATION_POLL_INTERVAL = 30000
const NOTIFICATION_POLL_JITTER_MAX = 15000

const initialSettings = loadSettings() || DEFAULT_SETTINGS()
let accountSettingsOverrideCache = false
if (accountSettings()) {
	accountSettingsOverrideCache = !writeStoredSettings(initialSettings)
}

export default {
	namespaced: true,
	state: {
		permission: notificationsSupported && Notification.permission,
		permissionPromptDismissed: isPermissionPromptDismissed(),
		askingPermission: false,
		settings: initialSettings,
		desktopNotifications: [],
		externalPollInterval: null,
		externalPollTimeout: null,
	},
	getters: {
		showNotificationPermissionPrompt(state) {
			return notificationsSupported && state.settings.notify && !state.permissionPromptDismissed && state.permission === 'default'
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
		// A ticket link can join as a different account than the one signed in on the site.
		setAccountScope({state}, scope) {
			if (!scope || scope === accountScope) return
			accountScope = scope
			accountSettingsOverrideCache = false
			if (typeof window !== 'undefined' && window.eventyay) {
				window.eventyay.notificationSettings = null
			}
			state.settings = loadSettings() || DEFAULT_SETTINGS()
		},
		applyAccountSettings({state}, settings) {
			const normalized = normalizeSettings(settings)
			if (!normalized) return
			state.settings = normalized
			accountSettingsOverrideCache = !writeStoredSettings(normalized)
			if (typeof window !== 'undefined' && window.eventyay) {
				window.eventyay.notificationSettings = normalized
			}
		},
		// sets state from browser permission and localStorage
		// TODO prevent switching of settings at app load
		pollExternals({state, dispatch}) {
			try {
				state.permission = notificationsSupported && Notification.permission
				state.permissionPromptDismissed = isPermissionPromptDismissed()
				const fromAccount = accountSettings()
				const settings = fromAccount ? readStoredSettings() : readFallbackSettings()
				if (accountSettingsOverrideCache && fromAccount) {
					if (storedSettingsMatch(settings, fromAccount)) {
						accountSettingsOverrideCache = false
						state.settings = settings
						return
					}
					state.settings = fromAccount
					accountSettingsOverrideCache = !writeStoredSettings(fromAccount)
					return
				}
				if (settings) {
					state.settings = settings
					return
				}
				if (fromAccount) {
					dispatch('applyAccountSettings', fromAccount)
				}
			} catch (error) {
				console.error('Could not refresh desktop notification settings.', error)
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
			try {
				localStorage.setItem('notificationPermissionPromptDismissed', 'true')
			} catch (error) {
				console.error('Could not persist notification prompt dismissal.', error)
			}
		},
		updateSettings({state}, settings) {
			state.settings = Object.assign({}, state.settings, settings)
			writeStoredSettings(state.settings)
		},
		async createDesktopNotification({state, getters, dispatch}, {title, body, tag, user, icon, onClose, onClick}) {
			const refreshPreferences = () => {
				try {
					dispatch('pollExternals')
				} catch (error) {
					console.error('Could not refresh desktop notification settings.', error)
				}
			}
			refreshPreferences()
			if (!getters.shouldNotify || document.hasFocus()) return // don't show desktop notification when we have focus
			if (user) {
				if (user.profile?.avatar?.url) {
					icon = user.profile.avatar.url
				} else {
					icon = await iconFromIdenticon(user)
				}
				refreshPreferences()
				if (!getters.shouldNotify || document.hasFocus()) return
			}
			// TODO set tag to handle multiple tabs
			let desktopNotification
			try {
				desktopNotification = new Notification(title ?? '', {body, icon, tag})
			} catch (error) {
				console.error('Could not show desktop notification.', error)
				return
			}
			desktopNotification.onclose = () => {
				onClose?.(desktopNotification)
				const index = state.desktopNotifications.indexOf(desktopNotification)
				if (index >= 0) state.desktopNotifications.splice(index, 1)
			}
			desktopNotification.onclick = () => {
				window.focus()
				onClick?.(desktopNotification)
			}
			state.desktopNotifications.push(desktopNotification)
			if (state.settings.playSounds) {
				try {
					const audio = new Audio(resolveNotificationSoundUrl())
					audio.play()?.catch?.((error) => {
						console.error('Could not play notification sound.', error)
					})
				} catch (error) {
					console.error('Could not play notification sound.', error)
				}
			}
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
