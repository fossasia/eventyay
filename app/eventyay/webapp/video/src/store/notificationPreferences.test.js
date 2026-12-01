import test from 'node:test'
import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'

import WebSocketClient from '../lib/WebSocketClient.js'
import {
	DEFAULT_NOTIFICATION_SETTINGS,
	applyPreferenceBootstrap,
	applyPreferenceResponse,
	bindPreferenceConnectionEvents,
	browserNotificationControls,
	canImportLegacySettings,
	getBrowserNotificationPermission,
	isPreferenceRequestCurrent,
	isServerPreferenceUpdateCurrent,
	parseLegacyNotificationSettings,
	resetPreferenceConnection,
	settingsForPreferenceBootstrap,
	settingsFromServerPreferences,
	updateBrowserLocalSettings,
} from './notificationPreferences.js'

test('browser permission status distinguishes supported and unsupported states', () => {
	assert.equal(getBrowserNotificationPermission(undefined), 'unsupported')
	for (const permission of ['default', 'granted', 'denied']) {
		assert.equal(getBrowserNotificationPermission({permission}), permission)
	}
	assert.equal(getBrowserNotificationPermission({permission: 'unknown'}), 'unsupported')
})

test('server preferences override defaults and missing values retain safe defaults', () => {
	assert.deepEqual(settingsFromServerPreferences({enabled: false, play_sounds: true}), {
		notify: false,
		playSounds: true,
	})
	assert.deepEqual(settingsFromServerPreferences({}), DEFAULT_NOTIFICATION_SETTINGS)
})

test('anonymous sessions retain browser-local notification preferences', () => {
	const localSettings = {notify: false, playSounds: true}
	assert.deepEqual(settingsForPreferenceBootstrap(null, localSettings), localSettings)
})

test('ticket sessions retain browser-local notification preferences', () => {
	const localSettings = {notify: true, playSounds: true}
	assert.deepEqual(settingsForPreferenceBootstrap(null, localSettings), localSettings)
})

test('browser-only users can update local settings while account sessions cannot', () => {
	for (const sessionType of ['anonymous', 'ticket', 'jwt']) {
		const state = {accountPreferencesResolved: true, accountPreferences: null}
		assert.equal(updateBrowserLocalSettings(state, {notify: false, playSounds: true}), true, sessionType)
		assert.deepEqual(state.settings, {notify: false, playSounds: true})
		assert.deepEqual(state.browserLocalSettings, {notify: false, playSounds: true})
	}

	const accountState = {
		accountPreferencesResolved: true,
		accountPreferences: {available: true},
		settings: {notify: false, playSounds: false},
	}
	assert.equal(updateBrowserLocalSettings(accountState, {notify: true, playSounds: true}), false)
	assert.deepEqual(accountState.settings, {notify: false, playSounds: false})
})

test('browser controls keep switches visible and permission messaging conditional', () => {
	const expected = {
		default: {showSettings: true, showPermissionButton: true, showDeniedMessage: false},
		granted: {showSettings: true, showPermissionButton: false, showDeniedMessage: false},
		denied: {showSettings: true, showPermissionButton: false, showDeniedMessage: true},
	}
	for (const [permission, result] of Object.entries(expected)) {
		assert.deepEqual(browserNotificationControls(true, permission), result)
		assert.deepEqual(browserNotificationControls(false, permission), {
			showSettings: false,
			showPermissionButton: false,
			showDeniedMessage: false,
		})
	}
})

test('profile notification switches are siblings of conditional permission messaging', () => {
	const source = readFileSync(new URL('../views/preferences/index.vue', import.meta.url), 'utf8')
	const lines = source.split('\n')
	const localTemplate = lines.findIndex(line => line.includes('template(v-if="notificationControls.showSettings")'))
	const deniedMessage = lines.findIndex(line => line.includes('notificationControls.showDeniedMessage'))
	const permissionButton = lines.findIndex(line => line.includes('notificationControls.showPermissionButton'))
	const notifySwitch = lines.findIndex(line => line.includes('name="notificationSettings.notify"')) - 1
	const soundsSwitch = lines.findIndex(line => line.includes('name="notificationSettings.playSounds"')) - 1
	const autoplay = lines.findIndex(line => line.includes("h2 {{ $t('Stream Autoplay') }}"))
	assert.ok(localTemplate >= 0)
	assert.ok(deniedMessage > localTemplate && deniedMessage < autoplay)
	assert.ok(permissionButton > localTemplate && permissionButton < autoplay)
	assert.ok(notifySwitch > localTemplate && notifySwitch < autoplay)
	assert.ok(soundsSwitch > localTemplate && soundsSwitch < autoplay)
	const childIndent = lines[localTemplate].match(/^\t*/)[0].length + 1
	for (const index of [deniedMessage, permissionButton, notifySwitch, soundsSwitch]) {
		assert.equal(lines[index].match(/^\t*/)[0].length, childIndent)
	}
	assert.match(lines[deniedMessage], /role="status".*aria-live="polite"/)
	assert.match(lines[deniedMessage], /Desktop notifications are blocked/)
})

test('authenticated account preferences override browser-local settings', () => {
	const account = {available: true, enabled: false, play_sounds: false, has_preferences: true}
	assert.deepEqual(settingsForPreferenceBootstrap(account, {notify: true, playSounds: true}), {
		notify: false,
		playSounds: false,
	})
})

test('null bootstrap clears account state and restores only local settings or defaults', () => {
	const state = {
		connectionGeneration: 4,
		accountPreferencesResolved: false,
		accountPreferences: {available: true, enabled: false, updated_at: '2026-01-02T00:00:00Z'},
		browserLocalSettings: {notify: true, playSounds: true},
		settings: {notify: false, playSounds: false},
	}
	applyPreferenceBootstrap(state, null)
	assert.equal(state.accountPreferences, null)
	assert.equal(state.accountPreferencesResolved, true)
	assert.deepEqual(state.settings, {notify: true, playSounds: true})
	assert.equal(state.connectionGeneration, 5)

	state.browserLocalSettings = null
	applyPreferenceBootstrap(state, null)
	assert.deepEqual(state.settings, DEFAULT_NOTIFICATION_SETTINGS)
})

test('switching accounts accepts the new bootstrap even with an older timestamp', () => {
	const state = {
		connectionGeneration: 1,
		accountPreferencesResolved: true,
		accountPreferences: {available: true, enabled: false, play_sounds: true, updated_at: '2026-01-03T00:00:00Z'},
		browserLocalSettings: {notify: true, playSounds: false},
		settings: {notify: false, playSounds: true},
	}
	applyPreferenceBootstrap(state, {
		available: true,
		enabled: true,
		play_sounds: false,
		has_preferences: true,
		updated_at: '2026-01-01T00:00:00Z',
	})
	assert.deepEqual(state.settings, {notify: true, playSounds: false})
	assert.equal(state.accountPreferences.updated_at, '2026-01-01T00:00:00Z')
})

test('old connection responses are rejected after disconnect or reconnect', () => {
	const state = {
		connectionGeneration: 1,
		accountPreferencesResolved: true,
		accountPreferences: {available: true, enabled: false, play_sounds: true, has_preferences: true, updated_at: '2026-01-02T00:00:00Z'},
		browserLocalSettings: {notify: true, playSounds: false},
		settings: {notify: false, playSounds: true},
	}
	const staleGeneration = state.connectionGeneration
	resetPreferenceConnection(state)
	assert.deepEqual(state.settings, DEFAULT_NOTIFICATION_SETTINGS)
	applyPreferenceBootstrap(state, {available: true, enabled: true, play_sounds: false, has_preferences: true, updated_at: '2026-01-01T00:00:00Z'})
	assert.equal(applyPreferenceResponse(state, {
		available: true,
		enabled: false,
		play_sounds: true,
		has_preferences: true,
		updated_at: '2026-01-04T00:00:00Z',
	}, staleGeneration), false)
	assert.deepEqual(state.settings, {notify: true, playSounds: false})
})

test('actual WebSocketClient reconnect resets preferences and rejects old requests', () => {
	const previousWebSocket = globalThis.WebSocket
	class FakeWebSocket {
		static CLOSED = 3
		constructor() {
			this.readyState = 1
		}
		addEventListener() {}
		close() {
			this.readyState = 2
		}
		send() {}
	}
	globalThis.WebSocket = FakeWebSocket
	const state = {
		connectionGeneration: 0,
		accountPreferencesResolved: false,
		accountPreferences: null,
		browserLocalSettings: {notify: true, playSounds: false},
		settings: {...DEFAULT_NOTIFICATION_SETTINGS},
	}
	const client = new WebSocketClient('ws://notifications.test', {pingInterval: 60_000})
	client.connect()
	let current = true
	let resets = 0
	const unbind = bindPreferenceConnectionEvents(
		client,
		() => current,
		() => {
			resets += 1
			resetPreferenceConnection(state)
		},
	)
	try {
		client.emit('joined')
		const accountA = {
			available: true,
			enabled: false,
			play_sounds: true,
			has_preferences: true,
			updated_at: '2026-01-03T00:00:00Z',
		}
		applyPreferenceBootstrap(state, accountA)
		const previousGeneration = state.connectionGeneration
		assert.deepEqual(state.settings, {notify: false, playSounds: true})

		client.reconnect()
		assert.equal(resets, 1)
		assert.equal(state.accountPreferences, null)
		assert.equal(state.accountPreferencesResolved, false)
		assert.deepEqual(state.settings, DEFAULT_NOTIFICATION_SETTINGS)
		assert.equal(isPreferenceRequestCurrent(state, previousGeneration), false)
		// A delayed refresh response uses the generation-aware mutation guard.
		assert.equal(applyPreferenceResponse(state, accountA, previousGeneration), false)
		// A delayed import response is rejected before its preference payload is applied.
		const staleImportResponse = {preferences: accountA, decision_confirmed: true}
		if (isPreferenceRequestCurrent(state, previousGeneration)) {
			applyPreferenceResponse(state, staleImportResponse.preferences, previousGeneration)
		}
		assert.deepEqual(state.settings, DEFAULT_NOTIFICATION_SETTINGS)

		client.emit('joined')
		const accountB = {
			available: true,
			enabled: true,
			play_sounds: false,
			has_preferences: true,
			updated_at: '2026-01-01T00:00:00Z',
		}
		applyPreferenceBootstrap(state, accountB)
		assert.deepEqual(state.settings, {notify: true, playSounds: false})
		assert.equal(state.accountPreferences.updated_at, accountB.updated_at)

		client.emit('closed')
		client.emit('reconnecting')
		assert.equal(resets, 2, 'closed and reconnecting for one transition reset only once')
		current = false
		client.emit('reconnecting')
		assert.equal(resets, 2, 'superseded API events are ignored')
	} finally {
		unbind()
		client.close()
		if (previousWebSocket === undefined) delete globalThis.WebSocket
		else globalThis.WebSocket = previousWebSocket
	}
})

test('legacy settings are importable only for an authenticated account without saved preferences', () => {
	const legacy = {notify: false, playSounds: true}
	assert.equal(canImportLegacySettings(null, legacy, false), false)
	assert.equal(canImportLegacySettings({available: true, has_preferences: true}, legacy, false), false)
	assert.equal(canImportLegacySettings({available: true, has_preferences: false}, legacy, false), true)
	assert.equal(canImportLegacySettings({available: true, has_preferences: false}, legacy, true), false)
})

test('legacy settings require valid JSON with both boolean fields', () => {
	assert.deepEqual(parseLegacyNotificationSettings('{"notify":false,"playSounds":true}'), {
		notify: false,
		playSounds: true,
	})
	for (const value of [null, '{', '[]', '{}', '{"notify":1,"playSounds":false}', '{"notify":true}']) {
		assert.equal(parseLegacyNotificationSettings(value), null)
	}
})

test('stale server responses cannot replace newer account settings after reconnect', () => {
	const current = {enabled: false, play_sounds: true, updated_at: '2026-01-02T00:00:00+00:00'}
	const stale = {enabled: true, play_sounds: false, updated_at: '2026-01-01T00:00:00+00:00'}
	const latest = {enabled: true, play_sounds: false, updated_at: '2026-01-03T00:00:00+00:00'}
	assert.equal(isServerPreferenceUpdateCurrent(stale, current), false)
	assert.equal(isServerPreferenceUpdateCurrent(latest, current), true)
	assert.equal(isServerPreferenceUpdateCurrent({updated_at: null}, null), true)
})

test('timestamp comparison preserves sub-millisecond ordering', () => {
	const older = {updated_at: '2026-01-01T00:00:00.000001+00:00'}
	const newer = {updated_at: '2026-01-01T00:00:00.000999+00:00'}
	assert.equal(isServerPreferenceUpdateCurrent(older, newer), false)
	assert.equal(isServerPreferenceUpdateCurrent(newer, older), true)
})
