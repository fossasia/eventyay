/**
 * Format an unread notification count for compact sidebar badges.
 * Matches the existing room badge cap of `99+`.
 */
export function formatUnreadCount(count) {
	if (!count || count <= 0) return 0
	return count > 99 ? '99+' : count
}
