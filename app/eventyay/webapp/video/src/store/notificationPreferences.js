export const DEFAULT_NOTIFICATION_SETTINGS = Object.freeze({
	notify: true,
	playSounds: false,
})

export function parseLegacyNotificationSettings(raw) {
	if (typeof raw !== 'string') return null
	try {
		const settings = JSON.parse(raw)
		if (!settings || Array.isArray(settings) || typeof settings !== 'object') return null
		if (typeof settings.notify !== 'boolean' || typeof settings.playSounds !== 'boolean') return null
		return {notify: settings.notify, playSounds: settings.playSounds}
	} catch {
		return null
	}
}

export function getBrowserNotificationPermission(notificationApi = globalThis.Notification) {
	if (!notificationApi) return 'unsupported'
	return ['default', 'granted', 'denied'].includes(notificationApi.permission)
		? notificationApi.permission
		: 'unsupported'
}

export function settingsFromServerPreferences(preferences) {
	return {
		notify: typeof preferences?.enabled === 'boolean'
			? preferences.enabled
			: DEFAULT_NOTIFICATION_SETTINGS.notify,
		playSounds: typeof preferences?.play_sounds === 'boolean'
			? preferences.play_sounds
			: DEFAULT_NOTIFICATION_SETTINGS.playSounds,
	}
}

export function settingsForPreferenceBootstrap(preferences, browserSettings) {
	if (preferences?.available) return settingsFromServerPreferences(preferences)
	return {...(browserSettings || DEFAULT_NOTIFICATION_SETTINGS)}
}

export function applyPreferenceBootstrap(state, preferences) {
	state.connectionGeneration += 1
	state.accountPreferencesResolved = true
	state.accountPreferences = preferences?.available ? preferences : null
	state.settings = settingsForPreferenceBootstrap(preferences, state.browserLocalSettings)
}

export function resetPreferenceConnection(state) {
	state.connectionGeneration += 1
	state.accountPreferencesResolved = false
	state.accountPreferences = null
	state.settings = {...DEFAULT_NOTIFICATION_SETTINGS}
}

export function applyPreferenceResponse(state, preferences, generation) {
	if (!isPreferenceRequestCurrent(state, generation)) return false
	if (!isServerPreferenceUpdateCurrent(preferences, state.accountPreferences)) return false
	state.accountPreferences = preferences
	state.settings = settingsFromServerPreferences(preferences)
	return true
}

export function canImportLegacySettings(preferences, legacySettings, dismissed) {
	return Boolean(preferences?.available && !preferences.has_preferences && legacySettings && !dismissed)
}

export function browserNotificationControls(isBrowserLocalSession, permission) {
	return {
		showSettings: isBrowserLocalSession,
		showPermissionButton: isBrowserLocalSession && permission === 'default',
		showDeniedMessage: isBrowserLocalSession && permission === 'denied',
	}
}

export function updateBrowserLocalSettings(state, settings) {
	if (!state.accountPreferencesResolved || state.accountPreferences?.available) return false
	const nextSettings = {
		notify: Boolean(settings.notify),
		playSounds: Boolean(settings.playSounds),
	}
	state.browserLocalSettings = nextSettings
	state.legacySettings = {...nextSettings}
	state.settings = {...nextSettings}
	return true
}

export function isPreferenceRequestCurrent(state, generation) {
	return generation === state.connectionGeneration && Boolean(state.accountPreferences?.available)
}

export function bindPreferenceConnectionEvents(connectionApi, isCurrentConnection, resetPreferences) {
	let awaitingBootstrap = true
	const resetForTransition = () => {
		if (!isCurrentConnection() || awaitingBootstrap) return
		awaitingBootstrap = true
		resetPreferences()
	}
	const markBootstrapReceived = () => {
		if (isCurrentConnection()) awaitingBootstrap = false
	}

	connectionApi.on('closed', resetForTransition)
	connectionApi.on('reconnecting', resetForTransition)
	connectionApi.on('joined', markBootstrapReceived)

	return () => {
		connectionApi.removeListener('closed', resetForTransition)
		connectionApi.removeListener('reconnecting', resetForTransition)
		connectionApi.removeListener('joined', markBootstrapReceived)
	}
}

function timestampInMicroseconds(value) {
	if (typeof value !== 'string') return null
	const milliseconds = Date.parse(value)
	if (!Number.isFinite(milliseconds)) return null
	const fractionalSeconds = value.match(/\.(\d+)(?=Z|[+-]\d\d:\d\d$)/i)?.[1] || ''
	const remainingMicroseconds = Number(`${fractionalSeconds}000000`.slice(3, 6))
	return milliseconds * 1000 + remainingMicroseconds
}

export function isServerPreferenceUpdateCurrent(incoming, current) {
	if (!current) return true
	if (!incoming) return false
	if (incoming.updated_at == null) return current.updated_at == null
	const incomingTime = timestampInMicroseconds(incoming.updated_at)
	if (incomingTime === null) return false
	if (current.updated_at == null) return true
	const currentTime = timestampInMicroseconds(current.updated_at)
	return currentTime !== null && incomingTime >= currentTime
}
