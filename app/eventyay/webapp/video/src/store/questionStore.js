export function createQuestionStore(getApi) {
	const resolveApi = typeof getApi === 'function' ? getApi : () => getApi
	const pendingVotes = new Set()

	return {
		namespaced: true,
		state: {
			questions: null
		},
		getters: {
			pinnedQuestion(state) {
				return state.questions?.find(q => q.is_pinned)
			}
		},
		actions: {
			async changeRoom({state}, room) {
				state.questions = null
				if (!room) return
				if (room.modules.some(module => module.type === 'question')) {
					state.questions = await resolveApi().call('question.list', {room: room.id})
				}
			},
			async submitQuestion({ state, rootState, dispatch }, payload) {
				const content = typeof payload === 'string' ? payload : payload.content
				const onSuccess = typeof payload === 'object' ? payload.onSuccess : null
				const onError = typeof payload === 'object' ? payload.onError : null
				const roomId = rootState.activeRoom.id
				const run = async () => {
					try {
						const result = await resolveApi().call('question.ask', { room: roomId, content })
						if (rootState.activeRoom?.id === roomId) {
							if (!state.questions) state.questions = []
							if (!state.questions.some(q => q.id === result.question.id)) {
								// add own question to the list since we're not getting a broadcast for own questions waiting in mod queue
								state.questions.push(result.question)
							}
						}
						onSuccess?.()
					} catch (error) {
						onError?.(error)
						throw error
					}
				}
				const sent = await dispatch('offlineInput/attempt', run, { root: true })
				return sent
			},
			async vote({ rootState, dispatch }, question) {
				if (pendingVotes.has(question.id)) return
				const roomId = rootState.activeRoom.id
				const voted = !question.voted
				pendingVotes.add(question.id)
				try {
					const run = async () => {
						await resolveApi().call('question.vote', { room: roomId, id: question.id, vote: voted })
						question.voted = voted
					}
					await dispatch('offlineInput/attempt', run, { root: true })
				} finally {
					pendingVotes.delete(question.id)
				}
			},
			approveQuestion({rootState}, question) {
				return resolveApi().call('question.update', {room: rootState.activeRoom.id, id: question.id, state: 'visible'})
			},
			archiveQuestion({rootState}, question) {
				return resolveApi().call('question.update', {room: rootState.activeRoom.id, id: question.id, state: 'archived', is_pinned: false})
			},
			unarchiveQuestion({rootState}, question) {
				return resolveApi().call('question.update', {room: rootState.activeRoom.id, id: question.id, state: 'visible'})
			},
			async archiveAll({state, rootState}) {
				if (!state.questions?.length) return
				const roomId = rootState.activeRoom.id
				const results = await Promise.allSettled(
					state.questions.map(question =>
						resolveApi().call('question.update', {room: roomId, id: question.id, state: 'archived', is_pinned: false})
					)
				)
				const rejected = results.find(result => result.status === 'rejected')
				if (rejected) throw rejected.reason
			},
			deleteQuestion({rootState}, question) {
				return resolveApi().call('question.delete', {room: rootState.activeRoom.id, id: question.id})
			},
			pinQuestion({rootState}, question) {
				return resolveApi().call('question.pin', {room: rootState.activeRoom.id, id: question.id})
			},
			// redirect per question menu unpin to global unpin
			unpinQuestion({dispatch}) {
				return dispatch('unpinAllQuestions')
			},
			unpinAllQuestions({rootState}) {
				return resolveApi().call('question.unpin', {room: rootState.activeRoom.id})
			},
			'api::question.created_or_updated'({state}, {question}) {
				const existingQuestion = state.questions.find(q => q.id === question.id)
				if (existingQuestion) {
					// assume all keys are already in place
					Object.assign(existingQuestion, question)
				} else {
					state.questions.push(question)
				}
			},
			'api::question.deleted'({state}, {id}) {
				const questionIndex = state.questions.findIndex(q => q.id === id)
				if (questionIndex > -1) {
					state.questions.splice(questionIndex, 1)
				}
			},
			'api::question.pinned'({state}, {id}) {
				for (const question of state.questions) {
					// unpin all other questions
					question.is_pinned = question.id === id
				}
			},
			'api::question.unpinned'({state}) {
				// TODO check room
				for (const question of state.questions) {
					// unpin all questions
					question.is_pinned = false
				}
			}
		}
	}
}
