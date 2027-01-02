/**
 * Regression tests for question and poll Vuex store actions.
 * Run: node --test src/store/questionStore.test.js
 */
import test from 'node:test'
import assert from 'node:assert/strict'
import { createQuestionStore } from './questionStore.js'
import { createPollStore } from './pollStore.js'

function defer() {
	let resolve
	let reject
	const promise = new Promise((res, rej) => {
		resolve = res
		reject = rej
	})
	return { promise, resolve, reject }
}

test('failed question vote preserves newer server score from broadcast', async () => {
	const voteRequest = defer()
	const api = {
		call(action) {
			if (action === 'question.vote') return voteRequest.promise
			throw new Error(`Unexpected call: ${action}`)
		}
	}
	const store = createQuestionStore(api)
	const question = { id: 'q-1', content: 'Hello?', score: 3, voted: false }
	store.state.questions = [question]
	const rootState = { activeRoom: { id: 'room-1' } }
	const dispatch = async (name, run) => {
		assert.equal(name, 'offlineInput/attempt')
		await run()
		return true
	}

	const votePromise = store.actions.vote({ state: store.state, rootState, dispatch }, question)

	// Server broadcast arrives while the vote request is still in flight
	store.actions['api::question.created_or_updated'](
		{ state: store.state },
		{ question: { id: 'q-1', score: 4 } }
	)
	assert.equal(question.score, 4)

	// Pending vote request rejects
	voteRequest.reject(new Error('question.inactive'))
	await assert.rejects(votePromise, /question\.inactive/)

	// Server score must remain intact and voted must remain false
	assert.equal(question.score, 4)
	assert.equal(question.voted, false)
})

test('duplicate question vote is ignored while one is in flight', async () => {
	const voteRequest = defer()
	let calls = 0
	const api = {
		call() {
			calls += 1
			return voteRequest.promise
		}
	}
	const store = createQuestionStore(api)
	const question = { id: 'q-2', content: 'Test?', score: 1, voted: false }
	const rootState = { activeRoom: { id: 'room-1' } }
	const dispatch = async (_name, run) => {
		await run()
		return true
	}

	const first = store.actions.vote({ rootState, dispatch }, question)
	const second = store.actions.vote({ rootState, dispatch }, question)

	assert.equal(calls, 1)
	voteRequest.resolve({ question: { ...question, score: 2 } })
	await Promise.all([first, second])
	assert.equal(question.voted, true)
})

test('slow question submit does not append into a different room after switching', async () => {
	const askRequest = defer()
	const api = {
		call() {
			return askRequest.promise
		}
	}
	const store = createQuestionStore(api)
	store.state.questions = []
	const rootState = { activeRoom: { id: 'room-1' } }
	const dispatch = async (_name, run) => {
		await run()
		return true
	}

	const submitPromise = store.actions.submitQuestion(
		{ state: store.state, rootState, dispatch },
		'Question for room 1'
	)

	// User switches rooms before the request resolves
	rootState.activeRoom = { id: 'room-2' }
	store.state.questions = []

	askRequest.resolve({ question: { id: 'q-old', content: 'Question for room 1' } })
	await submitPromise

	assert.equal(store.state.questions.length, 0)
})

test('failed poll vote does not overwrite newer poll answers', async () => {
	const voteRequest = defer()
	const api = {
		call() {
			return voteRequest.promise
		}
	}
	const store = createPollStore(api)
	const poll = { id: 'p-1', answers: undefined }
	const rootState = { activeRoom: { id: 'room-1' } }
	const dispatch = async (_name, run) => {
		await run()
		return true
	}

	const votePromise = store.actions.vote(
		{ rootState, dispatch },
		{ poll, option: { id: 'opt-1' } }
	)

	// Newer vote state is already recorded on the poll
	poll.answers = ['opt-2']

	voteRequest.reject(new Error('poll.vote'))
	await assert.rejects(votePromise, /poll\.vote/)

	assert.deepEqual(poll.answers, ['opt-2'])
})

test('stores resolve lazily initialized api client via getter', async () => {
	let liveApi = null
	const qStore = createQuestionStore(() => liveApi)
	const pStore = createPollStore(() => liveApi)

	// Simulate initApi() assigning the exported binding after store creation
	const calls = []
	liveApi = {
		async call(method, payload) {
			calls.push({ method, payload })
			return []
		}
	}

	await qStore.actions.changeRoom(
		{ state: qStore.state },
		{ id: 'room-1', modules: [{ type: 'question' }] }
	)
	await pStore.actions.changeRoom(
		{ state: pStore.state },
		{ id: 'room-1', modules: [{ type: 'poll' }] }
	)

	assert.deepEqual(calls, [
		{ method: 'question.list', payload: { room: 'room-1' } },
		{ method: 'poll.list', payload: { room: 'room-1' } }
	])
})

test('queued question submit triggers onSuccess/onError only when replay settles', async () => {
	let failNext = true
	const api = {
		async call() {
			if (failNext) {
				const err = new Error('question.inactive')
				err.apiError = { code: 'question.inactive' }
				throw err
			}
			return { question: { id: 'q-replayed', content: 'Queued question' } }
		}
	}
	const store = createQuestionStore(() => api)
	store.state.questions = []
	const rootState = { activeRoom: { id: 'room-1' } }
	let queuedRun = null
	const dispatch = async (_name, run) => {
		queuedRun = run
		return false
	}

	let succeeded = 0
	let lastError = null
	const sent = await store.actions.submitQuestion(
		{ state: store.state, rootState, dispatch },
		{
			content: 'Queued question',
			onSuccess: () => { succeeded += 1 },
			onError: (err) => { lastError = err }
		}
	)

	assert.equal(sent, false)
	assert.equal(succeeded, 0)
	assert.equal(lastError, null)

	// First replay fails: onError fires, onSuccess does not
	await assert.rejects(queuedRun(), /question\.inactive/)
	assert.equal(succeeded, 0)
	assert.equal(lastError?.apiError?.code, 'question.inactive')

	// Second replay succeeds: onSuccess fires
	failNext = false
	await queuedRun()
	assert.equal(succeeded, 1)
	assert.equal(store.state.questions.length, 1)
})
