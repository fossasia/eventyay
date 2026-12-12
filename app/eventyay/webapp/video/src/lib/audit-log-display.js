// Human-readable presentation of video AuditLog entries (see base/models/audit.py).
//
// Every audit type handled here is created by the backend services:
//   base/services/room.py   event.room.updated, event.room.deleted, event.room.reorder
//   base/services/event.py  event.room.added, event.tokens.generate, event.updated
//   base/services/user.py   auth.user.{traits,profile,pretalx_id}.changed,
//                           auth.user.{banned,deleted,silenced,reactivated,blocked,unblocked}
//   base/services/chat.py   chat.event.updated
//
// The payloads may contain full configuration snapshots, so this module only ever
// reports names and *which* settings changed, never raw values or JSON.

export const ACTIVITY_CATEGORIES = {
	room: { icon: 'mdi-door-open' },
	event: { icon: 'mdi-cog-outline' },
	access: { icon: 'mdi-key-variant' },
	user: { icon: 'mdi-account-outline' },
	moderation: { icon: 'mdi-shield-account-outline' },
	chat: { icon: 'mdi-chat-outline' },
	other: { icon: 'mdi-circle-small' }
}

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

function stableStringify(value) {
	try {
		return JSON.stringify(value === undefined ? null : value)
	} catch (e) {
		return String(value)
	}
}

/** Top-level keys whose value differs between two config snapshots. */
export function changedKeys(oldData, newData) {
	if (!isPlainObject(oldData) || !isPlainObject(newData)) return []
	const keys = new Set([...Object.keys(oldData), ...Object.keys(newData)])
	return [...keys].filter(key => stableStringify(oldData[key]) !== stableStringify(newData[key]))
}

/** Turns an unknown type such as "event.foo_bar.updated" into "Foo bar updated". */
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

/**
 * Lists the labels of changed settings. Settings without a known label are only
 * counted, so internal keys never reach the UI.
 */
function summarizeChanges(keys, labels, t) {
	// Follow the label map's order so the summary does not depend on payload key order.
	const named = []
	for (const [key, label] of Object.entries(labels)) {
		if (keys.includes(key) && !named.includes(label)) named.push(label)
	}
	const unnamed = keys.filter(key => !labels[key]).length
	if (unnamed) named.push(t('{{count}} other settings', { count: unnamed }))
	return named.join(', ')
}

/**
 * Describe one audit log entry as returned by `event.auditlog.list`.
 *
 * @param {object} entry  {id, timestamp, user, type, data}
 * @param {object} options
 * @param {function} options.t          translation function (i18next-style interpolation)
 * @param {function} [options.localize] resolves i18n dicts such as room names
 * @param {object}   [options.roomNames] map of room id -> current room name
 * @param {object}   [options.userNames] map of user id -> display name
 * @returns {{category: string, icon: string, categoryLabel: string, reference: string, message: string}}
 */
export function describeAuditEntry(entry, { t: translate, localize = defaultLocalize, roomNames = {}, userNames = {} } = {}) {
	// Values are rendered as text by Vue, so i18next must not HTML-escape them again.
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
			const name = (localize(snapshot.name) || defaultLocalize(snapshot.name) || '').trim()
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
	let message = ''

	switch (type) {
		case 'event.room.added': {
			category = 'room'
			reference = roomName(data.new)
			message = reference ? t('Created room “{{name}}”', { name: reference }) : t('Created a room')
			break
		}
		case 'event.room.updated': {
			category = 'room'
			const oldName = roomName(data.old)
			const newName = roomName(data.new)
			reference = newName || oldName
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
			reference = ids.length ? t('{{count}} rooms', { count: ids.length }) : ''
			message = names.length === ids.length && names.length
				? t('Changed the room order: {{rooms}}', { rooms: names.join(' → ') })
				: t('Changed the room order')
			break
		}
		case 'event.updated': {
			category = 'event'
			reference = t('Video settings')
			const keys = changedKeys(data.old, data.new)
			message = keys.length
				? t('Updated event settings: {{fields}}', { fields: summarizeChanges(keys, eventFieldLabels(t), t) })
				: t('Updated event settings')
			break
		}
		case 'event.tokens.generate': {
			category = 'access'
			reference = t('Access tokens')
			const number = Number(data.number)
			const days = Number(data.days)
			if (Number.isFinite(number) && number > 0 && Number.isFinite(days) && days > 0) {
				message = t('Generated {{count}} access tokens valid for {{days}} days', { count: number, days })
			} else {
				message = t('Generated access tokens')
			}
			break
		}
		case 'auth.user.traits.changed': {
			category = 'user'
			reference = userName()
			message = t('Updated user traits')
			break
		}
		case 'auth.user.profile.changed': {
			category = 'user'
			reference = userName()
			message = data.is_admin ? t('Updated a user profile as an administrator') : t('Updated user profile')
			break
		}
		case 'auth.user.pretalx_id.changed': {
			category = 'user'
			reference = userName()
			message = data.new ? t('Linked user to a speaker profile') : t('Unlinked user from a speaker profile')
			break
		}
		case 'chat.event.updated': {
			category = 'chat'
			reference = t('Chat message')
			message = data.by_same_user === false ? t('Moderated a chat message') : t('Edited a chat message')
			break
		}
		default: {
			if (MODERATION_TYPES[type]) {
				category = 'moderation'
				reference = userName()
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
		message
	}
}

/** User column text: display name, else a generic fallback (never a raw id). */
export function auditUserLabel(user, t) {
	if (!user) return t('System')
	const name = user.profile?.display_name
	if (typeof name === 'string' && name.trim()) return name.trim()
	return t('Unnamed user')
}

/** Returns the newest `limit` entries, newest first (ties broken by id). */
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
