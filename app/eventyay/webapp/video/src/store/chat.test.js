/**
 * Loading the chat history while switching between rooms.
 * Run: node --test src/store/chat.test.js
 */
import test from 'node:test'
import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
import {createStore} from 'vuex'

const storeSource = readFileSync(new URL('./chat.js', import.meta.url), 'utf8')
	.replace(/^import .*$/gm, '')
	.replace('export default', 'return')

const message = (channel, id) => ({
	event_id: id,
	channel,
	sender: 'user',
	event_type: 'channel.message',
	content: {type: 'text', body: `${channel} ${id}`}
})

const settle = () => new Promise(resolve => setImmediate(resolve))

// Every chat.fetch stays open until the test answers it, all other calls answer at once.
function createChat() {
	const fetches = []
	const api = {
		socketState: 'open',
		async call(name, data) {
			if (name === 'chat.subscribe') return {next_event_id: 1000, members: [], unread_pointer: 0}
			if (name !== 'chat.fetch') return {}
			return new Promise((resolve, reject) => {
				fetches.push({
					...data,
					async answer(...ids) {
						resolve({results: ids.map(id => message(data.channel, id)), users: {user: {id: 'user'}}})
						await settle()
					},
					async fail() {
						reject(new Error('call timed out'))
						await settle()
					}
				})
			})
		}
	}
	const chat = new Function('api', 'router', 'i18n', 'contentToPlainText', 'console', storeSource)(
		api, {}, {}, () => '', {error() {}}
	)
	const store = createStore({state: {connected: true, rooms: [], user: {id: 'user'}}, modules: {chat}})
	store.commit('chat/setJoinedChannels', [])
	store.commit('chat/setReadPointers', {})
	store.commit('chat/setNotificationCounts', {})
	return {
		fetches,
		leave: () => store.dispatch('chat/unsubscribe'),
		async open(channel) {
			store.dispatch('chat/unsubscribe')
			store.dispatch('chat/subscribe', {channel})
			await settle()
		},
		async loadOlder() {
			store.dispatch('chat/fetchMessages')
			await settle()
		},
		requested: () => fetches.map(fetch => fetch.channel),
		shown: () => store.state.chat.timeline.map(event => event.content.body),
		loading: () => store.state.chat.fetchingMessages
	}
}

test('a room opened while the previous one is loading shows its own messages', async () => {
	const chat = createChat()
	await chat.open('A')
	await chat.open('B')
	assert.deepEqual(chat.requested(), ['A', 'B'])

	await chat.fetches[1].answer(1, 2)
	assert.deepEqual(chat.shown(), ['B 1', 'B 2'])

	await chat.fetches[0].answer(3)
	assert.deepEqual(chat.shown(), ['B 1', 'B 2'])
	assert.equal(chat.loading(), false)
})

test('a room opened after the answer for a left room shows its messages', async () => {
	const chat = createChat()
	await chat.open('A')
	await chat.leave()
	await chat.fetches[0].answer(1)
	assert.deepEqual(chat.shown(), [])
	assert.equal(chat.loading(), false)

	await chat.open('B')
	assert.deepEqual(chat.requested(), ['A', 'B'])
	await chat.fetches[1].answer(2)
	assert.deepEqual(chat.shown(), ['B 2'])
})

test('returning to a room before its first answer shows each message once', async () => {
	const chat = createChat()
	await chat.open('A')
	await chat.open('B')
	await chat.open('A')
	assert.deepEqual(chat.requested(), ['A', 'B', 'A'])

	for (const fetch of chat.fetches) await fetch.answer(1, 2)
	assert.deepEqual(chat.shown(), ['A 1', 'A 2'])
	assert.equal(chat.loading(), false)
})

for (const outcome of ['answer', 'fail']) {
	test(`the current room keeps loading when an old request ends (${outcome})`, async () => {
		const chat = createChat()
		await chat.open('A')
		await chat.open('B')
		await chat.fetches[0][outcome](1)
		assert.equal(chat.loading(), true)

		await chat.loadOlder()
		assert.deepEqual(chat.requested(), ['A', 'B'])
		await chat.fetches[1].answer(2)
		assert.deepEqual(chat.shown(), ['B 2'])
		assert.equal(chat.loading(), false)
	})
}

test('a failed request does not block the next one', async () => {
	const chat = createChat()
	await chat.open('A')
	await chat.fetches[0].fail()
	assert.equal(chat.loading(), false)

	await chat.loadOlder()
	await chat.fetches[1].answer(1)
	assert.deepEqual(chat.shown(), ['A 1'])
})

test('older messages are loaded one page at a time', async () => {
	const chat = createChat()
	await chat.open('A')
	await chat.loadOlder()
	assert.equal(chat.fetches.length, 1)

	const ids = Array.from({length: 25}, (_, index) => index + 26)
	await chat.fetches[0].answer(...ids)
	await chat.loadOlder()
	assert.equal(chat.fetches[1].before_id, 26)
	await chat.fetches[1].answer(25)
	assert.deepEqual(chat.shown(), [25, ...ids].map(id => `A ${id}`))
})
