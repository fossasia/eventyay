// TODO sync dismissed announcements between tabs

import moment from 'moment'

// Same limit and localStorage keys as static/common/js/announcements.js on the public event pages.
const MAX_VISIBLE = 3

function loadDismissed() {
	return localStorage.dismissedAnnouncements ? JSON.parse(localStorage.dismissedAnnouncements) : []
}

// Remember ids as shown to the attendee, for all tabs. Returns the ones that are new.
function markKnown(ids) {
	const known = localStorage.knownAnnouncements ? JSON.parse(localStorage.knownAnnouncements) : []
	const added = ids.filter(id => !known.includes(id))
	if (added.length) localStorage.setItem('knownAnnouncements', JSON.stringify([...known, ...added]))
	return added
}

export default {
	namespaced: true,
	state: {
		rawAnnouncements: [],
		dismissedAnnouncements: loadDismissed(),
	},
	getters: {
		announcements(state, getters, rootState) {
			return state.rawAnnouncements.map(announcement => {
				const showUntil = announcement.show_until ? moment(announcement.show_until) : null
				return Object.assign({}, announcement, {
					show_until: showUntil,
					expired: showUntil?.isBefore(rootState.now)
				})
			})
		},
		visibleAnnouncements(state, getters, rootState) {
			const liveFeatures = rootState.world?.live_features || window.eventyay?.liveFeatures || {}
			if (!liveFeatures.announcements) return []
			return getters.announcements.filter(announcement => announcement.state === 'active' && !announcement.expired && !state.dismissedAnnouncements.includes(announcement.id)).slice(0, MAX_VISIBLE)
		}
	},
	mutations: {
		setAnnouncements(state, announcements) {
			for (const announcement of announcements) {
				if (announcement.show_until) announcement.show_until = moment(announcement.show_until)
			}
			state.rawAnnouncements = announcements
			// In a background tab the attendee has not seen them, so another tab may still notify.
			if (document.hasFocus()) markKnown(announcements.map(announcement => announcement.id))
		}
	},
	actions: {
		// dismiss announcement by saving into localStorage
		dismissAnnouncement({ state }, announcement) {
			// Read again: a public event page in another tab may have added to the list.
			state.dismissedAnnouncements = [...new Set([...state.dismissedAnnouncements, ...loadDismissed(), announcement.id])]
			localStorage.setItem('dismissedAnnouncements', JSON.stringify(state.dismissedAnnouncements))
		},
		// The server sets notify only for registered attendees and only when an announcement gets activated.
		async notifyAboutNew({ rootState, dispatch }, { id, text }) {
			// Another tab of the event may have the focus. Let it mark the announcement as known first.
			if (!document.hasFocus()) await new Promise(resolve => setTimeout(resolve, 1000))
			if (!markKnown([id]).length) return
			// Does nothing while this tab has the focus: the announcement is on the page already.
			return dispatch('notifications/createDesktopNotification', {
				title: rootState.world.title,
				body: text,
				tag: `announcement-${id}`
			}, { root: true })
		},
		async 'api::announcement.created_or_updated'({state, dispatch}, {notify, ...announcement}) {
			const existingAnnouncement = state.rawAnnouncements.find(a => a.id === announcement.id)
			if (existingAnnouncement) {
				// Archived is final. Messages are sent after commit, so an older one can arrive late.
				if (existingAnnouncement.state === 'archived' && announcement.state !== 'archived') return
				for (let [key, value] of Object.entries(announcement)) {
					if (key === 'show_until' && value) value = moment(value)
					existingAnnouncement[key] = value
				}
			} else {
				state.rawAnnouncements.unshift(announcement)
			}
			if (notify) await dispatch('notifyAboutNew', announcement)
		}
	}
}
