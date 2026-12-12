/**
 * Sidebar expanded/collapsed preference shared with the Home, Tickets and Talks
 * pages, which keep it under the same key (see static/common/js/sidebarState.js).
 */
const STORAGE_KEY = 'sidebar-minimized'

/** Returns true (collapsed), false (expanded) or null when nothing was saved yet. */
export function getSavedSidebarCollapsed() {
	try {
		const value = localStorage.getItem(STORAGE_KEY)
		return value === null ? null : value !== 'false'
	} catch {
		return null
	}
}

export function saveSidebarCollapsed(collapsed) {
	try {
		localStorage.setItem(STORAGE_KEY, collapsed ? 'true' : 'false')
	} catch {
		// Storage can be unavailable (private mode, quota); keep the in-memory state.
	}
}
