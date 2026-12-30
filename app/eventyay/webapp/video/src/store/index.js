import Vuex from 'vuex'
import { persistLanguage, changeLanguage } from 'i18n'
import { jwtDecode } from 'jwt-decode'
import api, { initApi } from 'lib/api'
import { logOperational } from 'lib/operationalLog'
import announcement from './announcement'
import chat from './chat'
import question from './question'
import poll from './poll'
import schedule from './schedule'
import notifications from './notifications'
import offlineInput from './offlineInput'
import moment from 'lib/timetravelMoment'
import { normalizeIframeConsentDomain } from 'lib/iframeConsentDomain'
import { interpretationRouting } from 'lib/interpretation-api'
import {
	STREAM_POLL_BASE_DELAY,
	isPermanentStreamPollError,
	nextStreamPollDelay,
	shouldStopAfterTransientErrors,
	streamPollJitter,
	streamIsActive,
	earliestFutureMs,
	keepLocalStreamOverEmptyServer,
	streamStartsInFuture,
	usesHttpStreamFallback,
} from './streamPolling'

import {
	buildLoginRedirectUrl,
	sanitizeLoginNextHash,
	shouldRedirectToLogin,
} from './loginRedirect'

export { sanitizeLoginNextHash }

let initialLoginNextUrl = null

export function setInitialLoginNextUrl(nextUrl) {
	initialLoginNextUrl = nextUrl || null
}

export function getLoginRedirectUrl() {
	return buildLoginRedirectUrl({
		loginUrl: window.eventyay?.loginUrl,
		initialNextUrl: initialLoginNextUrl,
		pathname: window.location.pathname,
		search: window.location.search,
		hash: window.location.hash,
	})
}

// Profile change notices arrive in bursts (one per linked persona), so refetches are batched.
const PUBLIC_PROFILE_REFRESH_DELAY = 250
const PUBLIC_PROFILE_MAX_RETRIES = 5
const PUBLIC_PROFILE_MAX_RETRY_DELAY = 8000
const PUBLIC_PROFILE_RECOVERY_DELAY = 30000
const USER_FETCH_BATCH_SIZE = 100
const pendingPublicProfileIds = new Set()
const roomViewerRevisions = new Map()
let publicProfileRefreshTimer = null
let publicProfileRefreshInFlight = false
let publicProfileRetryCount = 0

const CAPTION_SIZE_MIN = 12
const CAPTION_SIZE_MAX = 18
const CAPTION_SIZE_DEFAULT = 13
const CAPTION_SIZE_PRESETS = {
	auto: 13,
	small: 12,
	normal: 14,
	large: 16
}

function parseCaptionTextSize(raw) {
	if (raw == null || raw === '') return CAPTION_SIZE_DEFAULT
	if (CAPTION_SIZE_PRESETS[raw] != null) return CAPTION_SIZE_PRESETS[raw]
	const n = parseInt(raw, 10)
	if (!Number.isFinite(n)) return CAPTION_SIZE_DEFAULT
	return Math.min(CAPTION_SIZE_MAX, Math.max(CAPTION_SIZE_MIN, n))
}

function markSocketConnected(state) {
	state.connected = true
	state.reconnecting = false
	if (api && api.resumeAutoReconnect) api.resumeAutoReconnect()
}

function markSocketDisconnected(state) {
	state.connected = false
}

export default new Vuex.Store({
	state: {
		token: null,
		clientId: null,
		connected: false,
		reconnecting: false,
		socketCloseCode: null,
		fatalConnectionError: null,
		fatalError: null,
		roomFatalErrors: {},
		user: null,
		world: null,
		rooms: null,
		roomViewers: null,
		permissions: null,
		activeRoom: null,
		reactions: null,
		reactionBurst: null,
		mediaSourcePlaceholderRect: null,
		userLocale: null, // only used to force UI render
		userTimezone: null,
		profileEditorOpen: false,
		stageStreamCollapsed: false,
		streamPollInterval: null,
		streamBoundaryTimer: null,
		streamVisibilityHandler: null,
		streamPollingErrorCount: 0,
		streamPollingRetryDelay: STREAM_POLL_BASE_DELAY,
		lastKnownStreamId: null,
		now: moment(),
		unblockedIframeDomains: new Set(
			JSON.parse(localStorage.unblockedIframeDomains || '[]')
				.map((d) => normalizeIframeConsentDomain(d))
				.filter(Boolean)
		),
		interpretationStreamsByRoom: {},
		// Rooms whose chosen interpreter is not on air, so the original sound plays
		interpretationWaitingByRoom: {},
		youtubeTranslationsByRoom: {},
		activeRoomSidebarTab: null,
		roomSidebarCollapsedByRoom: {},
		interpretationVolume: (() => {
			const stored = parseFloat(localStorage.getItem('venueless-interpretation-volume'))
			return Number.isFinite(stored) ? Math.min(Math.max(stored, 0), 1) : 1.0
		})(),
		captionTextSize: parseCaptionTextSize(typeof localStorage !== 'undefined' ? localStorage.getItem('venueless-caption-text-size') : null)
	},
	getters: {
		hasPermission(state) {
			return (permission) => {
				return !!state.permissions?.includes(permission) || (permission.startsWith('room:') && state.activeRoom?.permissions?.includes(permission))
			}
		},
		isAdminMode(state) {
			if (Array.isArray(state.user?.traits) && state.user.traits.includes('admin')) return true
			if (typeof window !== 'undefined' && window.eventyay?.hasStaffSession) return true
			if (!state.token) return false
			try {
				const token = jwtDecode(state.token)
				return Array.isArray(token.traits) && token.traits.includes('admin')
			} catch {
				return false
			}
		},
		roomsLookup(state) {
			return state.rooms?.reduce((lookup, room) => {
				lookup[room.id] = room
				return lookup
			}, {})
		},
		eventRouting(state) {
			return interpretationRouting(state)
		},
		isInterpretationEnabled(state) {
			if (typeof window !== 'undefined') {
				if (Array.isArray(window.eventyay?.plugins)) {
					const hasPlugin = window.eventyay.plugins.some(p => p.includes('interpretation'))
					if (!hasPlugin) return false
				}
				if (!window.eventyay?.interpretationUrl || window.eventyay?.interpretationUrl === '/missing-url-registration/') {
					return false
				}
				if (window.eventyay?.interpretation?.isEnabled !== undefined) {
					return Boolean(window.eventyay.interpretation.isEnabled)
				}
				return true
			}
			return Boolean(state.world?.interpretation?.isEnabled)
		},
	},
	mutations: {
		updateRooms(state, rooms) {
			// preserve object references for media source
			if (state.rooms) {
				for (const [index, newRoom] of rooms.entries()) {
					const oldRoom = state.rooms.find(r => r.id === newRoom.id)
					if (oldRoom) {
						Object.assign(oldRoom, newRoom) // good enough?
						rooms.splice(index, 1, oldRoom)
					}
				}
			}
			state.rooms = rooms
		},
		reportMediaSourcePlaceholderRect(state, rect) {
			state.mediaSourcePlaceholderRect = rect
		},
		spawnReaction(state, emoji) {
			state.reactionBurst = {emoji, nonce: Date.now() + Math.random()}
		},
		setUserLocale(state, locale) {
			state.userLocale = locale
		},
		setProfileEditorOpen(state, open) {
			state.profileEditorOpen = Boolean(open)
		},
		clearRoomFatalError(state, roomId) {
			if (!roomId) return
			if (state.roomFatalErrors?.[roomId]) {
				const updated = {...state.roomFatalErrors}
				delete updated[roomId]
				state.roomFatalErrors = updated
			}
			if (state.fatalError?.roomId === roomId) {
				state.fatalError = null
			}
		},
		updateStageStreamCollapsed(state, stageStreamCollapsed) {
			state.stageStreamCollapsed = stageStreamCollapsed
		},
		updateNow(state) {
			state.now = moment()
		},
		updateInterpretationAudio(state, {roomId, interpretation}) {
			if (!roomId) return
			state.interpretationStreamsByRoom = {
				...state.interpretationStreamsByRoom,
				[roomId]: interpretation
			}
			state.youtubeTranslationsByRoom = state.interpretationStreamsByRoom
		},
		setInterpretationWaiting(state, {roomId, waiting}) {
			if (!roomId || Boolean(state.interpretationWaitingByRoom[roomId]) === waiting) return
			state.interpretationWaitingByRoom = {...state.interpretationWaitingByRoom, [roomId]: waiting}
		},
		updateYoutubeTransAudio(state, {roomId, youtubeTranslation}) {
			if (!roomId) return
			state.interpretationStreamsByRoom = {
				...state.interpretationStreamsByRoom,
				[roomId]: youtubeTranslation
			}
			state.youtubeTranslationsByRoom = state.interpretationStreamsByRoom
		},
		setStreamPollInterval(state, streamPollInterval) {
			state.streamPollInterval = streamPollInterval
		},
		setStreamBoundaryTimer(state, streamBoundaryTimer) {
			state.streamBoundaryTimer = streamBoundaryTimer
		},
		resetStreamPollingBackoff(state) {
			state.streamPollingErrorCount = 0
			state.streamPollingRetryDelay = STREAM_POLL_BASE_DELAY
		},
		incrementStreamPollingErrorCount(state) {
			state.streamPollingErrorCount += 1
		},
		setStreamPollingRetryDelay(state, delay) {
			state.streamPollingRetryDelay = delay
		},
		setStreamVisibilityHandler(state, handler) {
			state.streamVisibilityHandler = handler
		},
		setLastKnownStreamId(state, streamId) {
			state.lastKnownStreamId = streamId
		},
		setRoomCurrentStream(state, {roomId, stream}) {
			const room = state.rooms?.find(r => r.id === roomId)
			if (!room) return
			room.currentStream = stream
		},
		setRoomUpcomingStream(state, {roomId, stream, startsAt}) {
			const room = state.rooms?.find(r => r.id === roomId)
			if (!room) return
			room.upcomingStream = stream
			room.upcomingStreamStartsAt = startsAt
		},
		addUnblockedIframeDomain(state, domain) {
			const normalized = normalizeIframeConsentDomain(domain)
			if (!normalized) return
			// Replace the Set so watchers that track the reference see the change.
			state.unblockedIframeDomains = new Set([...state.unblockedIframeDomains, normalized])
		},
		setActiveRoomSidebarTab(state, tab) {
			state.activeRoomSidebarTab = tab
		},
		toggleRoomSidebar(state, { roomId, tab = 'chat' } = {}) {
			if (!roomId) return
			const val = state.roomSidebarCollapsedByRoom[roomId]
			const isCurrentlyCollapsed = val !== undefined ? Boolean(val) : true
			if (isCurrentlyCollapsed) {
				state.roomSidebarCollapsedByRoom = {
					...state.roomSidebarCollapsedByRoom,
					[roomId]: false
				}
				if (tab) {
					state.activeRoomSidebarTab = tab
				}
			} else if (state.activeRoomSidebarTab && state.activeRoomSidebarTab !== tab) {
				state.activeRoomSidebarTab = tab
			} else {
				state.roomSidebarCollapsedByRoom = {
					...state.roomSidebarCollapsedByRoom,
					[roomId]: true
				}
			}
		},
		setRoomSidebarCollapsed(state, { roomId, collapsed }) {
			if (!roomId) return
			state.roomSidebarCollapsedByRoom = {
				...state.roomSidebarCollapsedByRoom,
				[roomId]: Boolean(collapsed)
			}
		},
		setInterpretationVolume(state, volume) {
			const parsed = Number(volume)
			state.interpretationVolume = Number.isFinite(parsed) ? Math.min(Math.max(parsed, 0), 1) : 1.0
			try {
				localStorage.setItem('venueless-interpretation-volume', String(state.interpretationVolume))
			} catch (e) {
				console.warn('Failed to save interpretation volume', e)
			}
		},
		setCaptionTextSize(state, size) {
			state.captionTextSize = parseCaptionTextSize(size)
			try {
				localStorage.setItem('venueless-caption-text-size', String(state.captionTextSize))
			} catch (e) {
				console.warn('Failed to save caption text size', e)
			}
		}
	},
	actions: {
		login({state}, {token, clientId, inviteToken}) {
			state.token = token
			state.clientId = clientId
			state.inviteToken = inviteToken
		},
		connect({state, dispatch, commit}) {
			initApi({token: state.token, clientId: state.clientId, inviteToken: state.inviteToken, store: this})
			api.on('joined', async(serverState) => {
				markSocketConnected(state)
				state.socketCloseCode = null
				state.fatalConnectionError = null
				state.fatalError = null
				state.user = serverState['user.config']
				// state.user.profile = {}
				state.world = serverState['world.config'].world
				state.permissions = serverState['world.config'].permissions
				commit('chat/setJoinedChannels', serverState['chat.channels'])
				commit('chat/setReadPointers', serverState['chat.read_pointers'])
				commit('chat/setNotificationCounts', serverState['chat.notification_counts'])
				commit('announcement/setAnnouncements', serverState.announcements)
				commit('updateRooms', serverState['world.config'].rooms)
				// TODO ?
				// if (!state.user.profile.display_name) {
				// 	router.push('/').catch(() => {}) // force new users to welcome page
				// 	// TODO return after profile update?
				// }
				dispatch('schedule/fetch', {root: true})
				dispatch('offlineInput/flush')
				dispatch('refreshStreamPolling')
				if (pendingPublicProfileIds.size > 0) {
					dispatch('refreshPublicProfiles')
				}
			})
			api.on('closed', (code) => {
				state.reconnecting = false
				markSocketDisconnected(state)
				state.socketCloseCode = code
				dispatch('chat/disconnected', {root: true})
				dispatch('refreshStreamPolling')
			})
			api.on('error', error => {
				switch (error.code) {
				case 'world.unknown_world':
				case 'auth.invalid_token':
				case 'auth.denied':
				case 'auth.expired_token':
				case 'connection.replaced':
					state.fatalConnectionError = error
					api.close()
					break
				case 'auth.missing_token':
				case 'auth.missing_id_or_token': {
					api.close()
					const loginRedirectUrl = getLoginRedirectUrl()
					if (shouldRedirectToLogin({
						errorCode: error.code,
						isAuthenticated: Boolean(window.eventyay?.isAuthenticated),
						inviteToken: state.inviteToken,
						clientId: state.clientId,
						loginRedirectUrl,
					})) {
						window.location.replace(loginRedirectUrl)
						break
					}
					state.fatalConnectionError = error
					break
				}
				case 'server.fatal': {
					const roomId = state.activeRoom?.id ?? null
					const errorWithContext = {...error, roomId}
					if (roomId) {
						state.roomFatalErrors = {
							...state.roomFatalErrors,
							[roomId]: errorWithContext
						}
					} else {
						state.fatalError = errorWithContext
					}
					break
				}
				}
				// TODO handle generic fatal error?
			})
		},
		reconnect({state}) {
			if (!api || state.reconnecting) return
			state.reconnecting = api.reconnect() !== false
		},
		async updateUser({state, dispatch}, update) {
			const revisionAtStart = state.user?.profile_revision
			const result = await api.call('user.update', update)
			// Another tab published a newer account profile while this save was in flight.
			if (
				revisionAtStart != null &&
				state.user?.profile_revision != null &&
				state.user.profile_revision !== revisionAtStart
			) {
				return
			}
			for (const [key, value] of Object.entries(update)) {
				state.user[key] = value
			}
			if (result?.public_preview) {
				state.user.public_preview = result.public_preview
			}
			dispatch('chat/updateUser', {id: state.user.id, update})
		},
		async setProfileVisibility({state}, visibility) {
			// Accepts the Public/Anonymous/Private choice or the legacy boolean.
			const body = typeof visibility === 'string' ? {visibility} : {show_publicly: Boolean(visibility)}
			const result = await api.call('user.set_publicly_visible', body)
			const update = {
				show_publicly: (result && typeof result.show_publicly === 'boolean') ? result.show_publicly : Boolean(body.show_publicly)
			}
			if (result?.visibility) {
				update.visibility = result.visibility
			}
			if (result?.public_preview) {
				update.public_preview = result.public_preview
			}
			// Use Object.assign so Vue's reactivity proxy tracks the updated key
			state.user = Object.assign({}, state.user, update)
		},
		async refreshPublicProfiles({state, dispatch}) {
			if (publicProfileRefreshInFlight) return
			publicProfileRefreshInFlight = true
			try {
				const ids = Array.from(pendingPublicProfileIds)
				pendingPublicProfileIds.clear()
				const channels = state.chat.joinedChannels || []
				const chatMembers = state.chat.members || []
				const shown = ids.filter(id =>
					state.chat.usersLookup[id] ||
					chatMembers.some(member => member.id === id) ||
					state.roomViewers?.some(viewer => viewer.id === id) ||
					channels.some(channel => channel.members?.some(member => member.id === id))
				)
				for (let start = 0; start < shown.length; start += USER_FETCH_BATCH_SIZE) {
					let users
					try {
						users = await api.call('user.fetch', {ids: shown.slice(start, start + USER_FETCH_BATCH_SIZE)})
					} catch (error) {
						console.error('Could not refresh changed public profiles', error)
						for (const remainingId of shown.slice(start)) {
							pendingPublicProfileIds.add(remainingId)
						}
						if (publicProfileRetryCount < PUBLIC_PROFILE_MAX_RETRIES) {
							const delay = Math.min(PUBLIC_PROFILE_REFRESH_DELAY * (2 ** publicProfileRetryCount), PUBLIC_PROFILE_MAX_RETRY_DELAY)
							publicProfileRetryCount += 1
							clearTimeout(publicProfileRefreshTimer)
							publicProfileRefreshTimer = setTimeout(() => dispatch('refreshPublicProfiles'), delay)
						} else {
							// Keep retrying slowly so a transient outage does not leave stale identities cached.
							clearTimeout(publicProfileRefreshTimer)
							publicProfileRefreshTimer = setTimeout(() => dispatch('refreshPublicProfiles'), PUBLIC_PROFILE_RECOVERY_DELAY)
						}
						return
					}
					for (const user of Object.values(users || {})) {
						if (state.chat.usersLookup[user.id]) {
							state.chat.usersLookup[user.id] = user
						}
						const chatMemberIndex = state.chat.members?.findIndex(member => member.id === user.id) ?? -1
						if (chatMemberIndex >= 0) {
							state.chat.members[chatMemberIndex] = Object.assign({}, state.chat.members[chatMemberIndex], user)
						}
						const viewerIndex = state.roomViewers?.findIndex(viewer => viewer.id === user.id) ?? -1
						if (viewerIndex >= 0) {
							state.roomViewers[viewerIndex] = user
						}
						for (const channel of channels) {
							const memberIndex = channel.members?.findIndex(member => member.id === user.id) ?? -1
							if (memberIndex >= 0) {
								channel.members[memberIndex] = Object.assign({}, channel.members[memberIndex], user)
							}
						}
					}
				}
				publicProfileRetryCount = 0
				if (pendingPublicProfileIds.size > 0) {
					clearTimeout(publicProfileRefreshTimer)
					publicProfileRefreshTimer = setTimeout(() => dispatch('refreshPublicProfiles'), PUBLIC_PROFILE_REFRESH_DELAY)
				}
			} finally {
				publicProfileRefreshInFlight = false
			}
		},
		async fetchCurrentStream({state, getters, commit, dispatch}, roomId) {
			if (!roomId) return
			const room = state.rooms?.find(r => r.id === roomId)
			if (!room) return

			const { organizer, event } = getters.eventRouting
			if (!organizer || !event) return

			const url = `/api/v1/organizers/${encodeURIComponent(organizer)}/events/${encodeURIComponent(event)}/rooms/${roomId}/streams/current`
			const authHeader = api._config.token
				? `Bearer ${api._config.token}`
				: (api._config.clientId ? `Client ${api._config.clientId}` : null)
			const headers = { Accept: 'application/json' }
			if (authHeader) headers.Authorization = authHeader

			const response = await fetch(url, { headers, credentials: 'include', cache: 'no-store' })
			if (!response.ok && response.status !== 404) {
				const error = new Error(`Failed to fetch current stream: ${response.status}`)
				error.status = response.status
				throw error
			}

			let currentStream = response.status === 404 ? null : await response.json()
			const nowMs = moment.now()
			if (currentStream && !streamIsActive(currentStream, nowMs)) {
				currentStream = null
			}
			// A slot that just started locally must survive a cached "nothing is live"
			// response, but only for the cache window. A later 404 is a real stop.
			if (keepLocalStreamOverEmptyServer(room.currentStream, currentStream, nowMs)) {
				dispatch('scheduleStreamBoundary', roomId)
				return
			}
			const streamId = currentStream?.id || null
			const previousStreamId = room.currentStream?.id || null
			const previousStreamUrl = room.currentStream?.url || null
			const currentStreamUrl = currentStream?.url || null

			const previousConfig = JSON.stringify(room.currentStream?.config || {})
			const currentConfig = JSON.stringify(currentStream?.config || {})
			if (
				room.currentStream === undefined ||
				previousStreamId !== streamId ||
				previousStreamUrl !== currentStreamUrl ||
				previousConfig !== currentConfig
			) {
				commit('setRoomCurrentStream', { roomId, stream: currentStream })
			}
			if (state.lastKnownStreamId !== streamId) {
				commit('setLastKnownStreamId', streamId)
			}
			dispatch('scheduleStreamBoundary', roomId)
		},
		scheduleStreamBoundary({state, commit, dispatch}, roomId) {
			if (state.streamBoundaryTimer) {
				clearTimeout(state.streamBoundaryTimer)
				commit('setStreamBoundaryTimer', null)
			}
			if (!roomId || state.activeRoom?.id !== roomId) return
			const room = state.rooms?.find(r => r.id === roomId)
			const nowMs = moment.now()
			const at = earliestFutureMs([
				room?.currentStream?.end_time,
				room?.upcomingStream?.start_time,
			], nowMs)
			if (at == null) return
			const delay = Math.min(Math.max(at - nowMs + 250, 250), 2147483647)
			commit('setStreamBoundaryTimer', setTimeout(() => {
				dispatch('applyStreamBoundary', roomId)
			}, delay))
		},
		async applyStreamBoundary({state, commit, dispatch}, roomId) {
			commit('setStreamBoundaryTimer', null)
			if (!state.activeRoom || state.activeRoom.id !== roomId) return
			const room = state.rooms?.find(r => r.id === roomId)
			if (!room) return
			const nowMs = moment.now()
			if (streamIsActive(room.upcomingStream, nowMs)) {
				commit('setRoomCurrentStream', {roomId, stream: room.upcomingStream})
			} else if (room.currentStream && !streamIsActive(room.currentStream, nowMs)) {
				commit('setRoomCurrentStream', {roomId, stream: null})
			}
			try {
				await dispatch('fetchCurrentStream', roomId)
			} catch (error) {
				logOperational({
					action: 'stream.poll',
					outcome: 'failure',
					backend: 'live',
					error_code: 'boundary',
					status: typeof error?.status === 'number' ? error.status : undefined,
				})
				dispatch('scheduleStreamBoundary', roomId)
			}
		},
		refreshStreamPolling({state, dispatch}) {
			if (state.activeRoom?.id) {
				dispatch('startStreamPolling', state.activeRoom.id)
			}
		},
		startStreamPolling({state, commit, dispatch}, roomId) {
			dispatch('stopStreamPolling')

			const scheduleNext = (delay) => {
				commit('setStreamPollInterval', setTimeout(tick, delay))
			}

			const onVisibilityChange = () => {
				if (document.hidden) {
					if (state.streamPollInterval) {
						clearTimeout(state.streamPollInterval)
						commit('setStreamPollInterval', null)
					}
					return
				}
				dispatch('fetchCurrentStream', roomId).catch((error) => {
					logOperational({action: 'stream.poll', outcome: 'failure', backend: 'live', error_code: 'visibility', status: typeof error?.status === 'number' ? error.status : undefined})
				})
				// tick() exits without rescheduling while the tab is hidden; restart
				// fallback polling when the tab becomes visible again.
				if (!state.connected && !state.streamPollInterval) {
					scheduleNext(STREAM_POLL_BASE_DELAY)
				}
			}

			const handlePollError = (error) => {
				logOperational({action: 'stream.poll', outcome: 'failure', backend: 'live', error_code: isPermanentStreamPollError(error) ? 'permanent' : 'transient', status: typeof error?.status === 'number' ? error.status : undefined})
				if (isPermanentStreamPollError(error)) {
					dispatch('stopStreamPolling')
					return
				}
				commit('incrementStreamPollingErrorCount')
				if (shouldStopAfterTransientErrors(state.streamPollingErrorCount)) {
					dispatch('stopStreamPolling')
					return
				}
				commit('setStreamPollingRetryDelay', nextStreamPollDelay(state.streamPollingRetryDelay))
				scheduleNext(streamPollJitter(state.streamPollingRetryDelay))
			}

			const tick = async () => {
				if (!state.activeRoom || state.activeRoom.id !== roomId) {
					dispatch('stopStreamPolling')
					return
				}
				
				let shouldFetch = !document.hidden && usesHttpStreamFallback(state.connected);
				
				if (shouldFetch) {
					try {
						await dispatch('fetchCurrentStream', roomId)
						commit('resetStreamPollingBackoff')
						scheduleNext(streamPollJitter(STREAM_POLL_BASE_DELAY))
					} catch (error) {
						handlePollError(error)
					}
				} else {
					scheduleNext(STREAM_POLL_BASE_DELAY)
				}
			}

			commit('setStreamVisibilityHandler', onVisibilityChange)
			document.addEventListener('visibilitychange', onVisibilityChange)
			if (usesHttpStreamFallback(state.connected)) {
				scheduleNext(streamPollJitter(0))
				return
			}
			// The socket does not carry the current slot on join, so load it once.
			const retryConnectedFetch = () => {
				dispatch('fetchCurrentStream', roomId).catch((error) => {
					logOperational({action: 'stream.poll', outcome: 'failure', backend: 'live', error_code: isPermanentStreamPollError(error) ? 'permanent' : 'transient', status: typeof error?.status === 'number' ? error.status : undefined})
					if (isPermanentStreamPollError(error)) return
					commit('incrementStreamPollingErrorCount')
					if (shouldStopAfterTransientErrors(state.streamPollingErrorCount)) return
					commit('setStreamPollInterval', setTimeout(retryConnectedFetch, 3000))
				})
			}
			retryConnectedFetch()
		},
		stopStreamPolling({state, commit}) {
			if (state.streamPollInterval) {
				clearTimeout(state.streamPollInterval)
				commit('setStreamPollInterval', null)
			}
			if (state.streamBoundaryTimer) {
				clearTimeout(state.streamBoundaryTimer)
				commit('setStreamBoundaryTimer', null)
			}
			if (state.streamVisibilityHandler) {
				document.removeEventListener('visibilitychange', state.streamVisibilityHandler)
				commit('setStreamVisibilityHandler', null)
			}
			commit('resetStreamPollingBackoff')
		},
		async adminUpdateUser({dispatch}, update) {
			await api.call('user.admin.update', update)
			const userId = update.id
			delete update.id
			dispatch('chat/updateUser', {id: userId, update})
		},
		async createRoom({state}, room) {
			return await api.call('room.create', room)
		},
		async changeRoom({state, dispatch}, room) {
			state.activeRoom = room
			state.reactions = null
			state.roomViewers = null
			roomViewerRevisions.clear()
			if (room && state.roomFatalErrors?.[room.id]) {
				// preserve the last fatal error for the room without attempting to reconnect immediately
				return
			}
			if (room) {
				try {
					const { viewers } = await api.call('room.enter', {room: room.id})
					state.roomViewers = viewers || []
					if (state.roomFatalErrors?.[room.id]) {
						const {[room.id]: _removed, ...rest} = state.roomFatalErrors
						state.roomFatalErrors = rest
					}
				} catch {
					// room.enter failures are non-critical, continue with room change
					state.roomViewers = []
				}
			}
			dispatch('question/changeRoom', room)
			dispatch('poll/changeRoom', room)
		},
		async addReaction({state, commit}, reaction) {
			if (!state.activeRoom || !state.connected) return
			commit('spawnReaction', reaction)
			try {
				await api.call('room.react', {room: state.activeRoom.id, reaction})
			} catch (error) {
				console.error('Failed to send room reaction', {
					reaction,
					roomId: state.activeRoom.id,
					error
				})
			}
		},
		async updateRoomSchedule({state}, {room, schedule_data}) {
			return await api.call('room.schedule', {room: room.id, schedule_data})
		},
		async updateUserLocale({state}, locale) {
			await persistLanguage(locale)
			await changeLanguage(locale)
			state.userLocale = locale
		},
		updateUserTimezone({state}, timezone) {
			moment.tz.setDefault(timezone)
			state.userTimezone = timezone
			localStorage.userTimezone = timezone // TODO this bakes the auto-detected timezone into localStorage on first load, do we really want this?
		},
		unblockIframeDomain({state, commit}, domain) {
			commit('addUnblockedIframeDomain', domain)
			localStorage.unblockedIframeDomains = JSON.stringify(Array.from(state.unblockedIframeDomains))
			// TODO propagate between tabs?
		},
		'api::room.create'({state}, room) {
			state.rooms.push(room)
			// TODO ordering?
		},
		'api::room.delete'({state}, {id}) {
			const index = state.rooms.findIndex(room => room.id === id)
			if (index >= 0) {
				state.rooms.splice(index, 1)
			}
		},
		'api::room.reaction'({state}, {room, reactions}) {
			if (!reactions || !state.activeRoom) return
			if (String(state.activeRoom.id) !== String(room)) return
			state.reactions = {...reactions}
		},
		'api::world.updated'({state, commit, dispatch}, {world, rooms, permissions}) {
			state.world = world
			state.permissions = permissions
			commit('updateRooms', rooms)
		},
		// Backwards-compat: server emits 'event.updated' with a payload that contains both
		// 'world' and 'event' keys. Mirror the 'world.updated' handling here.
		'api::event.updated'({state, commit, dispatch}, payload) {
			const world = payload.world || payload.event || payload
			const rooms = payload.rooms || []
			const permissions = payload.permissions
			state.world = world
			state.permissions = permissions
			commit('updateRooms', rooms)
		},
		'api::world.schedule.updated'({state, commit, dispatch}, pretalx) {
			state.world.pretalx = pretalx
			dispatch('schedule/fetch', {root: true})
		},
		// Backwards-compat: server emits 'event.schedule.updated' with pretalx config
		'api::event.schedule.updated'({state, commit, dispatch}, pretalx) {
			if (!state.world) state.world = {}
			state.world.pretalx = pretalx
			dispatch('schedule/fetch', {root: true})
		},
		'api::world.user_count_change'({state, commit, dispatch}, {room, users}) {
			const targetRoom = state.rooms?.find(r => String(r.id) === String(room))
			if (targetRoom) {
				targetRoom.users = users
				commit('updateRooms', [...state.rooms])
			}
		},
		// Backwards-compat: server emits 'event.user_count_change'
		'api::event.user_count_change'({state, commit, dispatch}, {room, users}) {
			const targetRoom = state.rooms?.find(r => String(r.id) === String(room))
			if (targetRoom) {
				targetRoom.users = users
				commit('updateRooms', [...state.rooms])
			}
		},
		'api::room.schedule'({state}, {room, schedule_data}) {
			room = state.rooms.find(r => r.id === room)
			if (!room) return
			room.schedule_data = schedule_data
		},
		'api::user.updated'({state, dispatch}, update) {
			if (
				update?.profile_revision != null &&
				state.user?.profile_revision != null &&
				update.profile_revision < state.user.profile_revision
			) {
				return
			}
			let effectiveUpdate = update
			if (state.user?.profile_revision != null && update?.profile_revision == null && update) {
				// public_preview and visibility are derived from the profile, so they are stale whenever the profile is.
				const { profile, show_publicly, visibility, account_name, public_preview, ...rest } = update
				effectiveUpdate = rest
			}
			// Replace nested objects (e.g. profile/slides) so Vue tracks kiosk setting changes.
			state.user = Object.assign({}, state.user, effectiveUpdate)
			dispatch('chat/updateUser', {id: state.user.id, update: effectiveUpdate})
		},
		'api::user.public_profile.changed'({state, dispatch}, {id} = {}) {
			if (!id || String(id) === String(state.user?.id)) return
			pendingPublicProfileIds.add(String(id))
			clearTimeout(publicProfileRefreshTimer)
			publicProfileRefreshTimer = setTimeout(() => dispatch('refreshPublicProfiles'), PUBLIC_PROFILE_REFRESH_DELAY)
		},
		'api::room.viewer.added'({state}, {user, profile_revision: revision}) {
			if (!state.roomViewers || !user?.id) return
			if (revision != null) {
				const previousRevision = roomViewerRevisions.get(user.id)
				if (previousRevision != null && revision < previousRevision) return
				roomViewerRevisions.set(user.id, revision)
			}
			// overwrite existing user
			const index = state.roomViewers.findIndex(u => u.id === user.id)
			if (index >= 0) {
				state.roomViewers[index] = user
			} else {
				state.roomViewers.push(user)
			}
		},
		'api::room.viewer.removed'({state}, {user_id: userId, profile_revision: revision}) {
			if (!state.roomViewers || !userId) return
			if (revision != null) {
				const previousRevision = roomViewerRevisions.get(userId)
				if (previousRevision != null && revision < previousRevision) return
				roomViewerRevisions.set(userId, revision)
			}
			const index = state.roomViewers.findIndex(u => u.id === userId)
			if (index >= 0) {
				state.roomViewers.splice(index, 1)
			}
		},
		'api::room.stream.change'({state, commit, dispatch}, {stream, reload}) {
			if (!state.activeRoom) return
			const room = state.rooms.find(r => r.id === state.activeRoom.id)
			if (!room) return
			const nowMs = moment.now()
			if (stream && streamStartsInFuture(stream, nowMs)) {
				commit('setRoomUpcomingStream', {
					roomId: room.id,
					stream,
					startsAt: stream.start_time || null,
				})
				dispatch('scheduleStreamBoundary', room.id)
				return
			}
			if (stream && !streamIsActive(stream, nowMs)) {
				if (!room.currentStream || room.currentStream.id === stream.id) {
					commit('setRoomCurrentStream', { roomId: room.id, stream: null })
					commit('setLastKnownStreamId', null)
				}
				dispatch('scheduleStreamBoundary', room.id)
				return
			}
			const streamId = stream?.id || null
			commit('setRoomCurrentStream', { roomId: room.id, stream })
			commit('setLastKnownStreamId', streamId)
			dispatch('scheduleStreamBoundary', room.id)
			if (reload && usesHttpStreamFallback(state.connected)) {
				dispatch('fetchCurrentStream', room.id).catch(() => {
					// Stream refresh failures are non-critical
				})
			}
		},
		'api::room.stream.will_change'({state, commit, dispatch}, {stream, starts_at}) {
			if (!state.activeRoom) return
			const room = state.rooms.find(r => r.id === state.activeRoom.id)
			if (!room) return
			commit('setRoomUpcomingStream', {
				roomId: room.id,
				stream,
				startsAt: starts_at || stream?.start_time || null,
			})
			dispatch('scheduleStreamBoundary', room.id)
		}
	},
	modules: {
		announcement,
		chat,
		question,
		poll,
		schedule,
		notifications,
		offlineInput,
	}
})
