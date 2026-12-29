import api from 'lib/api'
import {isActiveRoom, roomListAction} from './roomData.js'

export default {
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
		changeRoom: roomListAction('question', 'questions'),
		async submitQuestion({ state, rootState, dispatch }, question) {
			const roomId = rootState.activeRoom.id
			const run = async () => {
				const visit = rootState.roomVisit
				const result = await api.call('question.ask', { room: roomId, content: question })
				if (visit !== rootState.roomVisit || !isActiveRoom(rootState, roomId) || !state.questions) return
				if (state.questions.some(q => q.id === result.question.id)) return
				// add own question to the list since we're not getting a broadcast for own questions waiting in mod queue
				state.questions.push(result.question)
			}
			const sent = await dispatch('offlineInput/attempt', run, { root: true })
			return sent
		},
		async vote({ state, rootState, dispatch }, question) {
			const roomId = rootState.activeRoom.id
			const voted = !question.voted
			const run = async () => {
				await api.call('question.vote', { room: roomId, id: question.id, vote: voted })
				question.voted = voted
			}
			await dispatch('offlineInput/attempt', run, { root: true })
		},
		approveQuestion({state, rootState}, question) {
			return api.call('question.update', {room: rootState.activeRoom.id, id: question.id, state: 'visible'})
			// update handled in create_or_update
			// TODO error handling
		},
		archiveQuestion({state, rootState}, question) {
			return api.call('question.update', {room: rootState.activeRoom.id, id: question.id, state: 'archived', is_pinned: false})
			// update handled in create_or_update
			// TODO error handling
		},
		unarchiveQuestion({state, rootState}, question) {
			return api.call('question.update', {room: rootState.activeRoom.id, id: question.id, state: 'visible'})
			// update handled in create_or_update
			// TODO error handling
		},
		archiveAll({state, rootState}) {
			// just send all updates in parallel
			for (const question of state.questions) {
				api.call('question.update', {room: rootState.activeRoom.id, id: question.id, state: 'archived', is_pinned: false})
			}
		},
		deleteQuestion({state, rootState}, question) {
			return api.call('question.delete', {room: rootState.activeRoom.id, id: question.id})
			// update handled in api::question.deleted
			// TODO error handling
		},
		pinQuestion({state, rootState}, question) {
			return api.call('question.pin', {room: rootState.activeRoom.id, id: question.id})
		},
		// redirect per question menu unpin to global unpin
		unpinQuestion({dispatch}) {
			return dispatch('unpinAllQuestions')
		},
		unpinAllQuestions({state, rootState}) {
			return api.call('question.unpin', {room: rootState.activeRoom.id})
		},
		'api::question.created_or_updated'({state, rootState}, {question}) {
			if (!state.questions || !isActiveRoom(rootState, question.room_id)) return
			const existingQuestion = state.questions.find(q => q.id === question.id)
			if (existingQuestion) {
				// assume all keys are already in place
				Object.assign(existingQuestion, question)
			} else {
				state.questions.push(question)
			}
		},
		'api::question.deleted'({state, rootState}, {room, id}) {
			if (!state.questions || !isActiveRoom(rootState, room)) return
			const questionIndex = state.questions.findIndex(q => q.id === id)
			if (questionIndex > -1) {
				state.questions.splice(questionIndex, 1)
			}
		},
		'api::question.pinned'({state, rootState}, {room, id}) {
			if (!state.questions || !isActiveRoom(rootState, room)) return
			for (const question of state.questions) {
				// unpin all other questions
				question.is_pinned = question.id === id
			}
		},
		'api::question.unpinned'({state, rootState}, {room}) {
			if (!state.questions || !isActiveRoom(rootState, room)) return
			for (const question of state.questions) {
				// unpin all questions
				question.is_pinned = false
			}
		}
	}
}
