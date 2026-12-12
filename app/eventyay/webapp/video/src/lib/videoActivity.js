/**
 * Turns video audit log entries into the readable rows of "Recent video activity"
 * on the Video dashboard. The full "Video activity" page keeps the raw entries.
 *
 * describeActivity returns:
 *   category  badge key for the Type column, see getCategoryBadge
 *   message   short description of what happened
 *   roomId / roomName  the room the entry is about, if any
 *   userId    the user the entry is about, if any
 */

export function getCategoryBadge(category, t) {
	switch (category) {
		case 'room': return { icon: 'mdi-door-open', label: t('Room') }
		case 'settings': return { icon: 'mdi-cog-outline', label: t('Settings') }
		case 'user': return { icon: 'mdi-account-outline', label: t('User') }
		case 'moderation': return { icon: 'mdi-shield-account-outline', label: t('Moderation') }
		case 'chat': return { icon: 'mdi-chat-outline', label: t('Chat') }
		case 'access': return { icon: 'mdi-key-outline', label: t('Access') }
		default: return { icon: 'mdi-history', label: t('Log') }
	}
}

// Turns an unknown action id like "poll.option.added" into "Poll option added".
function humanizeType(type) {
	const words = String(type || '').split(/[._:]+/).filter(Boolean).join(' ')
	return words ? words.charAt(0).toUpperCase() + words.slice(1) : ''
}

function roomEntry(data, message) {
	return {
		category: 'room',
		message,
		roomId: data.object != null ? String(data.object) : null,
		roomName: data.new?.name || data.old?.name || null
	}
}

function userEntry(category, data, message) {
	return {
		category,
		message,
		userId: data.object != null ? String(data.object) : null
	}
}

export function describeActivity(entry, t) {
	const data = (entry.data && typeof entry.data === 'object') ? entry.data : {}
	switch (entry.type) {
		case 'event.room.added':
			return roomEntry(data, t('Room created'))
		case 'event.room.updated':
			return roomEntry(data, t('Room settings changed'))
		case 'event.room.deleted':
			return roomEntry(data, t('Room deleted'))
		case 'event.room.reorder':
			return { category: 'room', message: t('Room order changed') }
		case 'event.updated':
			return { category: 'settings', message: t('Video settings changed') }
		case 'event.tokens.generate': {
			const count = Number(data.number) || 0
			return {
				category: 'access',
				message: count === 1 ? t('1 access token created') : t('{{count}} access tokens created', { count })
			}
		}
		case 'auth.user.banned':
			return userEntry('moderation', data, t('User banned'))
		case 'auth.user.silenced':
			return userEntry('moderation', data, t('User silenced'))
		case 'auth.user.reactivated':
			return userEntry('moderation', data, t('User reactivated'))
		case 'auth.user.deleted':
			return userEntry('moderation', data, t('User deleted'))
		case 'auth.user.blocked':
			return userEntry('user', data, t('Blocked a user from direct messages'))
		case 'auth.user.unblocked':
			return userEntry('user', data, t('Unblocked a user from direct messages'))
		case 'auth.user.profile.changed':
			return userEntry('user', data, t('Profile updated'))
		case 'auth.user.traits.changed':
			return userEntry('user', data, t('User permissions changed'))
		case 'auth.user.pretalx_id.changed':
			return userEntry('user', data, t('Speaker profile link changed'))
		case 'chat.event.updated':
			return {
				category: 'chat',
				message: data.new?.content?.type === 'deleted' ? t('Chat message deleted') : t('Chat message edited')
			}
		default:
			return { category: 'other', message: humanizeType(entry.type) }
	}
}

/** Ids of the users that the given entries are about, to look up their names. */
export function getActivityUserIds(entries) {
	const ids = new Set()
	for (const entry of entries) {
		if (entry.type?.startsWith('auth.user.') && entry.data?.object != null) {
			ids.add(String(entry.data.object))
		}
	}
	return [...ids]
}

/**
 * Builds the table rows of "Recent video activity". The reference links to the room or
 * user page only when the organizer may open it.
 */
export function buildActivityRows(entries, { t, localize, formatTime, rooms, usersById, canEditRooms, canViewUsers }) {
	return entries.map(entry => {
		const activity = describeActivity(entry, t)
		const row = {
			id: entry.id,
			when: formatTime(entry.timestamp),
			userName: entry.user?.profile?.display_name || '-',
			category: activity.category,
			badge: getCategoryBadge(activity.category, t),
			message: activity.message,
			reference: null,
			link: null
		}
		if (activity.roomId) {
			const room = rooms.find(r => String(r.id) === activity.roomId)
			row.reference = localize(room?.name || activity.roomName) || null
			if (room && row.reference && canEditRooms) {
				row.link = { name: 'admin:rooms:item', params: { roomId: room.id } }
			}
		} else if (activity.userId) {
			const user = usersById[activity.userId]
			row.reference = user?.profile?.display_name || null
			if (user && row.reference && canViewUsers) {
				row.link = { name: 'admin:user', params: { userId: user.id } }
			}
		}
		return row
	})
}
