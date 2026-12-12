/**
 * Saved expanded/collapsed sidebar state of the Video app, per area:
 *
 * - organizer: shared with the Home, Tickets and Talks pages, which use the same
 *   key and values (see static/common/js/sidebarState.js).
 * - attendee: the rooms list keeps its own key, so choices made there never
 *   change the organizer sidebar.
 */
const AREAS = {
	organizer: {
		key: 'sidebar-minimized',
		collapsedByDefault: true,
		parse: value => value !== 'false',
		serialize: collapsed => (collapsed ? 'true' : 'false')
	},
	attendee: {
		key: 'sidebarCollapsed',
		collapsedByDefault: false,
		parse: value => value === '1',
		serialize: collapsed => (collapsed ? '1' : '')
	}
}

/** Returns true (collapsed), false (expanded) or null when nothing was saved yet. */
export function getSavedSidebarCollapsed(area) {
	const { key, parse } = AREAS[area]
	try {
		const value = localStorage.getItem(key)
		return value === null ? null : parse(value)
	} catch (error) {
		console.warn(`Could not read the saved ${area} sidebar state.`, error)
		return null
	}
}

export function saveSidebarCollapsed(area, collapsed) {
	const { key, serialize } = AREAS[area]
	try {
		localStorage.setItem(key, serialize(collapsed))
	} catch (error) {
		console.warn(`Could not save the ${area} sidebar state.`, error)
	}
}

/** The state to show: the saved choice, or the area's default when there is none. */
export function resolveSidebarCollapsed(area, saved) {
	return saved ?? AREAS[area].collapsedByDefault
}

/** Organizer routes use the shared organizer state, every other route the attendee one. */
export function getSidebarArea(isOrganizerRoute) {
	return isOrganizerRoute ? 'organizer' : 'attendee'
}

export function loadSavedSidebarState() {
	return {
		organizer: getSavedSidebarCollapsed('organizer'),
		attendee: getSavedSidebarCollapsed('attendee')
	}
}

/** Flips the sidebar of one area, saves the choice in `saved` and storage, and returns it. */
export function toggleSidebarCollapsed(saved, area) {
	const collapsed = !resolveSidebarCollapsed(area, saved[area])
	saved[area] = collapsed
	saveSidebarCollapsed(area, collapsed)
	return collapsed
}
