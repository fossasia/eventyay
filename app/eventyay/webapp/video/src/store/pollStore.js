export function createPollStore(getApi) {
	const resolveApi = typeof getApi === 'function' ? getApi : () => getApi
	const pendingVotes = new Set()

	return {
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
			async changeRoom({state}, room) {
				state.polls = null
				if (!room) return
				if (room.modules.some(module => module.type === 'poll')) {
					state.polls = await resolveApi().call('poll.list', {room: room.id})
				}
			},
			createPoll({rootState}, {content, options}) {
				// enumerate poll options order attributes
				options.forEach((option, index) => option.order = index + 1)
				return resolveApi().call('poll.create', {room: rootState.activeRoom.id, content, options})
			},
			updatePoll({rootState}, {poll, update}) {
				return resolveApi().call('poll.update', {room: rootState.activeRoom.id, id: poll.id, ...update})
			},
			async vote({ rootState, dispatch }, { poll, option }) {
				if (pendingVotes.has(poll.id)) return
				const roomId = rootState.activeRoom.id
				pendingVotes.add(poll.id)
				try {
					const run = async () => {
						await resolveApi().call('poll.vote', { room: roomId, id: poll.id, options: [option.id] })
						poll.answers = [option.id]
					}
					const sent = await dispatch('offlineInput/attempt', run, { root: true })
					if (!sent) return
				} finally {
					pendingVotes.delete(poll.id)
				}
			},
			openPoll({rootState}, poll) {
				return resolveApi().call('poll.update', {room: rootState.activeRoom.id, id: poll.id, state: 'open'})
			},
			closePoll({rootState}, poll) {
				return resolveApi().call('poll.update', {room: rootState.activeRoom.id, id: poll.id, state: 'closed'})
			},
			redraftPoll({rootState}, poll) {
				return resolveApi().call('poll.update', {room: rootState.activeRoom.id, id: poll.id, state: 'draft'})
			},
			archivePoll({rootState}, poll) {
				return resolveApi().call('poll.update', {room: rootState.activeRoom.id, id: poll.id, state: 'archived', is_pinned: false})
			},
			unarchivePoll({rootState}, poll) {
				return resolveApi().call('poll.update', {room: rootState.activeRoom.id, id: poll.id, state: 'open'})
			},
			async archiveAll({state, rootState}) {
				if (!state.polls?.length) return
				const roomId = rootState.activeRoom.id
				const results = await Promise.allSettled(
					state.polls.map(poll =>
						resolveApi().call('poll.update', {room: roomId, id: poll.id, state: 'archived', is_pinned: false})
					)
				)
				const rejected = results.find(result => result.status === 'rejected')
				if (rejected) throw rejected.reason
			},
			deletePoll({rootState}, poll) {
				return resolveApi().call('poll.delete', {room: rootState.activeRoom.id, id: poll.id})
			},
			pinPoll({rootState}, poll) {
				return resolveApi().call('poll.pin', {room: rootState.activeRoom.id, id: poll.id})
			},
			// redirect per poll menu unpin to global unpin
			unpinPoll({dispatch}) {
				return dispatch('unpinAllPolls')
			},
			unpinAllPolls({rootState}) {
				return resolveApi().call('poll.unpin', {room: rootState.activeRoom.id})
			},
			'api::poll.created_or_updated'({state}, {poll}) {
				const existingPoll = state.polls.find(q => q.id === poll.id)
				if (existingPoll) {
					for (const [key, value] of Object.entries(poll)) {
						existingPoll[key] = value
					}
				} else {
					state.polls.push(poll)
				}
			},
			'api::poll.deleted'({state}, {id}) {
				const pollIndex = state.polls.findIndex(q => q.id === id)
				if (pollIndex > -1) {
					state.polls.splice(pollIndex, 1)
				}
			},
			'api::poll.pinned'({state}, {id}) {
				for (const poll of state.polls) {
					// unpin all other polls
					poll.is_pinned = poll.id === id
				}
			},
			'api::poll.unpinned'({state}) {
				// TODO check room
				for (const poll of state.polls) {
					// unpin all polls
					poll.is_pinned = false
				}
			}
		}
	}
}
