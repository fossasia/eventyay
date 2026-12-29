import api from 'lib/api'
import {isActiveRoom, roomListAction} from './roomData.js'

export default {
	namespaced: true,
	state: {
		polls: null
	},
	getters: {
		pinnedPoll(state) {
			return state.polls?.find(q => q.is_pinned)
		}
	},
	actions: {
		changeRoom: roomListAction('poll', 'polls'),
		createPoll({state, rootState}, {content, options}) {
			// enumerate poll options order attributes
			options.forEach((option, index) => option.order = index + 1)
			return api.call('poll.create', {room: rootState.activeRoom.id, content, options})
		},
		updatePoll({state, rootState}, {poll, update}) {
			return api.call('poll.update', {room: rootState.activeRoom.id, id: poll.id, ...update})
			// update handled in create_or_update
			// TODO error handling
		},
		async vote({ state, rootState, dispatch }, { poll, option }) {
			const roomId = rootState.activeRoom.id
			const run = async () => {
				await api.call('poll.vote', { room: roomId, id: poll.id, options: [option.id] })
				poll.answers = [option.id]
			}
			const sent = await dispatch('offlineInput/attempt', run, { root: true })
			if (!sent) return
		},
		openPoll({state, rootState}, poll) {
			return api.call('poll.update', {room: rootState.activeRoom.id, id: poll.id, state: 'open'})
			// update handled in create_or_update
			// TODO error handling
		},
		closePoll({state, rootState}, poll) {
			return api.call('poll.update', {room: rootState.activeRoom.id, id: poll.id, state: 'closed'})
			// update handled in create_or_update
			// TODO error handling
		},
		redraftPoll({state, rootState}, poll) {
			return api.call('poll.update', {room: rootState.activeRoom.id, id: poll.id, state: 'draft'})
			// update handled in create_or_update
			// TODO error handling
		},
		archivePoll({state, rootState}, poll) {
			return api.call('poll.update', {room: rootState.activeRoom.id, id: poll.id, state: 'archived', is_pinned: false})
			// update handled in create_or_update
			// TODO error handling
		},
		unarchivePoll({state, rootState}, poll) {
			return api.call('poll.update', {room: rootState.activeRoom.id, id: poll.id, state: 'open'})
			// update handled in create_or_update
			// TODO error handling
		},
		archiveAll({state, rootState}) {
			// just send all updates in parallel
			for (const poll of state.polls) {
				api.call('poll.update', {room: rootState.activeRoom.id, id: poll.id, state: 'archived', is_pinned: false})
			}
		},
		deletePoll({state, rootState}, poll) {
			return api.call('poll.delete', {room: rootState.activeRoom.id, id: poll.id})
			// update handled in api::poll.deleted
			// TODO error handling
		},
		pinPoll({state, rootState}, poll) {
			return api.call('poll.pin', {room: rootState.activeRoom.id, id: poll.id})
		},
		// redirect per poll menu unpin to global unpin
		unpinPoll({dispatch}) {
			return dispatch('unpinAllPolls')
		},
		unpinAllPolls({state, rootState}) {
			return api.call('poll.unpin', {room: rootState.activeRoom.id})
		},
		'api::poll.created_or_updated'({state, rootState}, {poll}) {
			if (!state.polls || !isActiveRoom(rootState, poll.room_id)) return
			const existingPoll = state.polls.find(q => q.id === poll.id)
			if (existingPoll) {
				for (const [key, value] of Object.entries(poll)) {
					existingPoll[key] = value
				}
			} else {
				state.polls.push(poll)
			}
		},
		'api::poll.deleted'({state, rootState}, {room, id}) {
			if (!state.polls || !isActiveRoom(rootState, room)) return
			const pollIndex = state.polls.findIndex(q => q.id === id)
			if (pollIndex > -1) {
				state.polls.splice(pollIndex, 1)
			}
		},
		'api::poll.pinned'({state, rootState}, {room, id}) {
			if (!state.polls || !isActiveRoom(rootState, room)) return
			for (const poll of state.polls) {
				// unpin all other polls
				poll.is_pinned = poll.id === id
			}
		},
		'api::poll.unpinned'({state, rootState}, {room}) {
			if (!state.polls || !isActiveRoom(rootState, room)) return
			for (const poll of state.polls) {
				// unpin all polls
				poll.is_pinned = false
			}
		}
	}
}
