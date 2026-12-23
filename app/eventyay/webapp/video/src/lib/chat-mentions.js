const MENTION_BOUNDARIES = new Set([' ', '\n', '\t', '(', '[', '{', '<', '.', ',', ';', ':', '!', '?', '\'', '"', '`'])
const MENTION_SEARCH_STOP_CHARS = new Set(['(', '[', '{', '<', '.', ',', ';', ':', '!', '?', '\'', '"', '`', '@'])

export function getMentionMatch (text) {
	if (typeof text !== 'string' || !text) return null
	let index = text.length - 1
	while (index >= 0 && !MENTION_SEARCH_STOP_CHARS.has(text[index])) {
		index -= 1
	}
	if (index < 0 || text[index] !== '@') return null
	if (index > 0 && !MENTION_BOUNDARIES.has(text[index - 1])) return null
	return {
		index,
		search: text.slice(index + 1),
	}
}

export function filterMentionCandidates (users, searchTerm = '') {
	if (!Array.isArray(users)) return []
	const normalized = typeof searchTerm === 'string' ? searchTerm.trim().toLowerCase() : ''
	return users
		.filter(user => {
			if (!user || user.id === null || user.id === undefined || user.deleted) return false
			if (user.moderation_state === 'banned') return false
			const displayName = user.profile?.display_name
			if (typeof displayName !== 'string' || !displayName.trim()) return false
			if (!normalized) return true
			return displayName.toLowerCase().includes(normalized)
		})
		.sort((a, b) => a.profile.display_name.toLowerCase().localeCompare(b.profile.display_name.toLowerCase()))
}

export function mergeMentionCandidates (primaryUsers, secondaryUsers) {
	const merged = []
	const seenIds = new Set()
	for (const list of [primaryUsers, secondaryUsers]) {
		if (!Array.isArray(list)) continue
		for (const user of list) {
			if (!user || user.id === null || user.id === undefined) continue
			const key = String(user.id)
			if (seenIds.has(key)) continue
			seenIds.add(key)
			merged.push(user)
		}
	}
	return merged
}
