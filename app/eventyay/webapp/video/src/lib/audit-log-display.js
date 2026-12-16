export const ACTIVITY_CATEGORIES = {
	room: { icon: 'mdi-door-open' },
	event: { icon: 'mdi-cog-outline' },
	access: { icon: 'mdi-key-variant' },
	user: { icon: 'mdi-account-outline' },
	moderation: { icon: 'mdi-shield-account-outline' },
	chat: { icon: 'mdi-chat-outline' },
	other: { icon: 'mdi-circle-small' }
}

export const USER_REFERENCE_TYPES = new Set([
	'auth.user.traits.changed',
	'auth.user.profile.changed',
	'auth.user.pretalx_id.changed',
	'auth.user.banned',
	'auth.user.deleted',
	'auth.user.silenced',
	'auth.user.reactivated',
	'auth.user.blocked',
	'auth.user.unblocked'
])

const MODERATION_TYPES = {
	'auth.user.banned': 'banned',
	'auth.user.deleted': 'deleted',
	'auth.user.silenced': 'silenced',
	'auth.user.reactivated': 'reactivated',
	'auth.user.blocked': 'blocked',
	'auth.user.unblocked': 'unblocked'
}

function isPlainObject(value) {
	return value !== null && typeof value === 'object' && !Array.isArray(value)
}

function defaultLocalize(value) {
	if (typeof value === 'string') return value
	if (isPlainObject(value)) {
		const first = Object.values(value).find(v => typeof v === 'string' && v.trim())
		return first || ''
	}
	return ''
}

function deepEqual(a, b, depth = 0) {
	if (Object.is(a, b)) return true
	if (a == null || b == null) return (a ?? null) === (b ?? null)
	if (typeof a !== 'object' || typeof b !== 'object' || depth > 20) return false
	if (Array.isArray(a) !== Array.isArray(b)) return false
	if (Array.isArray(a)) {
		if (a.length !== b.length) return false
		return a.every((item, idx) => deepEqual(item, b[idx], depth + 1))
	}
	const aKeys = Object.keys(a)
	const bKeys = Object.keys(b)
	if (aKeys.length !== bKeys.length) return false
	return aKeys.every(key => Object.prototype.hasOwnProperty.call(b, key) && deepEqual(a[key], b[key], depth + 1))
}

export function changedKeys(oldData, newData) {
	if (!isPlainObject(oldData) || !isPlainObject(newData)) return []
	const keys = new Set([...Object.keys(oldData), ...Object.keys(newData)])
	return [...keys].filter(key => !deepEqual(oldData[key], newData[key]))
}

export function humanizeType(type) {
	if (typeof type !== 'string' || !type.trim()) return ''
	const parts = type.split('.').filter(Boolean)
	if (parts.length > 1 && ['event', 'auth', 'chat'].includes(parts[0])) parts.shift()
	const text = parts.join(' ').replace(/[_-]+/g, ' ').replace(/\s+/g, ' ').trim()
	return text ? text.charAt(0).toUpperCase() + text.slice(1) : ''
}

function roomFieldLabels(t) {
	return {
		name: t('Name'),
		description: t('Description'),
		picture: t('Picture'),
		module_config: t('Content modules'),
		trait_grants: t('Permissions'),
		force_join: t('Auto-join'),
		pretalx_id: t('Schedule link'),
		schedule_data: t('Schedule data'),
		sorting_priority: t('Position')
	}
}

function eventFieldLabels(t) {
	return {
		title: t('Title'),
		theme: t('Theme'),
		locale: t('Language'),
		date_locale: t('Date format'),
		timezone: t('Time zone'),
		roles: t('Roles'),
		trait_grants: t('Permissions'),
		bbb_defaults: t('BigBlueButton defaults'),
		jitsi_defaults: t('Jitsi defaults'),
		janus_defaults: t('Janus defaults'),
		zoom_defaults: t('Zoom defaults'),
		pretalx: t('Schedule integration'),
		video_player: t('Video player'),
		connection_limit: t('Connection limit'),
		iframe_blockers: t('Embedded content'),
		track_room_views: t('Room view tracking'),
		track_event_views: t('Event view tracking'),
		live_features: t('Live features'),
		onsite_traits: t('On-site attendee traits'),
		conftool_url: t('ConfTool integration'),
		conftool_password: t('ConfTool integration')
	}
}

function summarizeChanges(keys, labels, t) {
	const named = []
	for (const [key, label] of Object.entries(labels)) {
		if (keys.includes(key) && !named.includes(label)) named.push(label)
	}
	const unnamed = keys.filter(key => !labels[key]).length
	if (unnamed) {
		named.push(
			unnamed === 1
				? t('1 other setting')
				: t('{{count}} other settings', { count: unnamed })
		)
	}
	return named.join(', ')
}

function resolveLocalizedString(value, localize = defaultLocalize) {
	if (typeof value === 'string') return value.trim()
	const primary = localize(value)
	if (typeof primary === 'string' && primary.trim()) return primary.trim()
	const fallback = defaultLocalize(value)
	return typeof fallback === 'string' ? fallback.trim() : ''
}

function snapshotDisplayName(...snapshots) {
	for (const snapshot of snapshots) {
		if (!isPlainObject(snapshot)) continue
		const name = snapshot.display_name
		if (typeof name === 'string' && name.trim()) return name.trim()
	}
	return ''
}

function isKioskSnapshot(snapshot) {
	return isPlainObject(snapshot) && ('slides' in snapshot || 'room_id' in snapshot || 'show_reactions' in snapshot)
}

export function describeAuditEntry(entry, { t: translate, localize = defaultLocalize, roomNames = {}, userNames = {}, kioskNames = {} } = {}) {
	const t = (key, params) => translate(key, params ? { ...params, interpolation: { escapeValue: false } } : undefined)
	const type = typeof entry?.type === 'string' ? entry.type : ''
	const data = isPlainObject(entry?.data) ? entry.data : {}
	const categoryLabels = {
		room: t('Room'),
		event: t('Event'),
		access: t('Access'),
		user: t('User'),
		moderation: t('Moderation'),
		chat: t('Chat'),
		other: t('Activity')
	}

	const roomName = (...snapshots) => {
		for (const snapshot of snapshots) {
			if (!isPlainObject(snapshot)) continue
			const name = resolveLocalizedString(snapshot.name, localize)
			if (name) return name
		}
		const objectId = data.object != null ? String(data.object) : null
		if (objectId && roomNames[objectId]) return roomNames[objectId]
		return ''
	}
	const userName = () => {
		const objectId = data.object != null ? String(data.object) : null
		if (objectId && userNames[objectId]) return userNames[objectId]
		return ''
	}

	let category = 'other'
	let reference = ''
	let referenceRoute = null
	let message = ''

	const objectId = data.object != null ? String(data.object).trim() : ''
	const isAvailableRoom = Boolean(objectId && Object.prototype.hasOwnProperty.call(roomNames, objectId))

	switch (type) {
		case 'event.room.added': {
			category = 'room'
			reference = roomName(data.new)
			if (isAvailableRoom) referenceRoute = { name: 'admin:rooms:item', params: { roomId: objectId } }
			message = reference ? t('Created room “{{name}}”', { name: reference }) : t('Created a room')
			break
		}
		case 'event.room.updated': {
			category = 'room'
			const oldName = roomName(data.old)
			const newName = roomName(data.new)
			reference = newName || oldName
			if (isAvailableRoom) referenceRoute = { name: 'admin:rooms:item', params: { roomId: objectId } }
			const keys = changedKeys(data.old, data.new)
			if (oldName && newName && oldName !== newName) {
				message = t('Renamed room “{{old}}” to “{{name}}”', { old: oldName, name: newName })
			} else if (keys.length) {
				message = t('Updated room settings: {{fields}}', { fields: summarizeChanges(keys, roomFieldLabels(t), t) })
			} else {
				message = reference ? t('Updated room “{{name}}”', { name: reference }) : t('Updated a room')
			}
			break
		}
		case 'event.room.deleted': {
			category = 'room'
			reference = roomName(data.old)
			message = reference ? t('Deleted room “{{name}}”', { name: reference }) : t('Deleted a room')
			break
		}
		case 'event.room.reorder': {
			category = 'room'
			const ids = Array.isArray(data.id_list) ? data.id_list.map(String) : []
			const names = ids.map(id => roomNames[id]).filter(Boolean)
			reference = ids.length
				? (ids.length === 1 ? t('1 room') : t('{{count}} rooms', { count: ids.length }))
				: ''
			message = names.length === ids.length && names.length
				? t('Changed the room order: {{rooms}}', { rooms: names.join(' → ') })
				: t('Changed the room order')
			break
		}
		case 'event.updated': {
			category = 'event'
			reference = t('Video settings')
			referenceRoute = { name: 'admin:config' }
			const keys = changedKeys(data.old, data.new)
			message = keys.length
				? t('Updated event settings: {{fields}}', { fields: summarizeChanges(keys, eventFieldLabels(t), t) })
				: t('Updated event settings')
			break
		}
		case 'event.tokens.generate': {
			category = 'access'
			reference = t('Access tokens')
			referenceRoute = { name: 'admin:users' }
			const number = Number(data.number)
			const days = Number(data.days)
			if (Number.isFinite(number) && number > 0 && Number.isFinite(days) && days > 0) {
				if (number === 1 && days === 1) {
					message = t('Generated 1 access token valid for 1 day')
				} else if (number === 1) {
					message = t('Generated 1 access token valid for {{days}} days', { days })
				} else if (days === 1) {
					message = t('Generated {{count}} access tokens valid for 1 day', { count: number })
				} else {
					message = t('Generated {{count}} access tokens valid for {{days}} days', { count: number, days })
				}
			} else {
				message = t('Generated access tokens')
			}
			break
		}
		case 'auth.user.traits.changed': {
			category = 'user'
			reference = userName()
			if (objectId) referenceRoute = { name: 'admin:user', params: { userId: objectId } }
			message = t('Updated user traits')
			break
		}
		case 'auth.user.profile.changed': {
			category = 'user'
			const isConfirmedPerson = Boolean(objectId && Object.prototype.hasOwnProperty.call(userNames, objectId))
			const isAvailableKiosk = Boolean(!isConfirmedPerson && objectId && Object.prototype.hasOwnProperty.call(kioskNames, objectId))
			const isKiosk = isAvailableKiosk || (!isConfirmedPerson && (isKioskSnapshot(data.new) || isKioskSnapshot(data.old)))
			if (isKiosk) {
				reference = (isAvailableKiosk && kioskNames[objectId]) || snapshotDisplayName(data.new, data.old)
				if (isAvailableKiosk) referenceRoute = { name: 'admin:kiosks:item', params: { kioskId: objectId } }
				message = t('Updated kiosk profile')
			} else {
				reference = userName() || snapshotDisplayName(data.new, data.old)
				if (objectId) referenceRoute = { name: 'admin:user', params: { userId: objectId } }
				message = data.is_admin ? t('Updated a user profile as an administrator') : t('Updated user profile')
			}
			break
		}
		case 'auth.user.pretalx_id.changed': {
			category = 'user'
			reference = userName()
			if (objectId) referenceRoute = { name: 'admin:user', params: { userId: objectId } }
			message = data.new ? t('Linked user to a speaker profile') : t('Unlinked user from a speaker profile')
			break
		}
		case 'chat.event.updated': {
			category = 'chat'
			reference = t('Chat message')
			const actorId = entry?.user?.id != null ? String(entry.user.id) : null
			const senderId = data.new?.sender ?? data.old?.sender ?? null
			const isSameUser = actorId && senderId != null
				? actorId === String(senderId)
				: data.by_same_user !== false
			message = isSameUser ? t('Edited a chat message') : t('Moderated a chat message')
			break
		}
		default: {
			if (MODERATION_TYPES[type]) {
				category = 'moderation'
				reference = userName()
				if (objectId && type !== 'auth.user.deleted') {
					referenceRoute = { name: 'admin:user', params: { userId: objectId } }
				}
				const action = MODERATION_TYPES[type]
				const named = {
					banned: () => t('Banned user'),
					deleted: () => t('Deleted user'),
					silenced: () => t('Silenced user'),
					reactivated: () => t('Reactivated user'),
					blocked: () => t('Blocked a user'),
					unblocked: () => t('Unblocked a user')
				}
				message = named[action]()
			} else {
				category = 'other'
				message = humanizeType(type) || t('Unknown activity')
			}
		}
	}

	return {
		category,
		icon: ACTIVITY_CATEGORIES[category].icon,
		categoryLabel: categoryLabels[category],
		reference,
		referenceRoute,
		message
	}
}

export function auditEntryActor(entry) {
	if (!entry?.user) return null
	if (
		entry.type === 'auth.user.traits.changed' &&
		entry.user.id != null &&
		entry.data?.object != null &&
		String(entry.user.id) === String(entry.data.object)
	) {
		return null
	}
	return entry.user
}

export function auditUserLabel(user, t) {
	if (!user) return t('System')
	const name = user.profile?.display_name
	if (typeof name === 'string' && name.trim()) return name.trim()
	return t('Unnamed user')
}

export function extractReferencedUserIds(entries) {
	if (!Array.isArray(entries)) return []
	const ids = new Set()
	for (const entry of entries) {
		if (!USER_REFERENCE_TYPES.has(entry?.type)) continue
		const raw = entry?.data?.object
		if (raw == null) continue
		const id = String(raw).trim()
		if (id) ids.add(id)
	}
	return [...ids]
}

export function buildRoomNamesMap(rooms, localize = defaultLocalize) {
	const names = {}
	if (!Array.isArray(rooms)) return names
	for (const room of rooms) {
		if (!room || room.id == null) continue
		const name = resolveLocalizedString(room.name, localize)
		if (name) names[String(room.id)] = name
	}
	return names
}

export function formatAuditRows(
	entries,
	{
		t,
		localize = defaultLocalize,
		roomNames = {},
		userNames = {},
		kioskNames = {},
		formatWhen = ts => (ts ? String(ts) : '–'),
		formatFullWhen = ts => (ts ? String(ts) : '')
	} = {}
) {
	if (!Array.isArray(entries)) return []
	return entries.map(entry => {
		const actor = auditEntryActor(entry)
		const description = describeAuditEntry(entry, {
			t,
			localize,
			roomNames,
			userNames,
			kioskNames
		})
		return {
			id: entry.id,
			entry,
			when: formatWhen(entry.timestamp),
			fullTimestamp: formatFullWhen(entry.timestamp),
			userObj: actor,
			user: auditUserLabel(actor, t),
			hasUser: Boolean(actor),
			...description
		}
	})
}

export function latestEntries(entries, limit = 10) {
	if (!Array.isArray(entries)) return []
	return [...entries]
		.sort((a, b) => {
			const diff = new Date(b.timestamp).getTime() - new Date(a.timestamp).getTime()
			if (diff) return diff
			return Number(b.id || 0) - Number(a.id || 0)
		})
		.slice(0, limit)
}
