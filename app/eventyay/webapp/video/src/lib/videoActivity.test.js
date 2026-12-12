import test from 'node:test'
import assert from 'node:assert/strict'
import { describeActivity, getActivityUserIds, getCategoryBadge } from './videoActivity.js'

const t = (key, params = {}) => key.replace(/{{(\w+)}}/g, (_, name) => String(params[name]))

test('room entries describe the action and keep the room reference', () => {
	assert.deepEqual(describeActivity({ type: 'event.room.updated', data: { object: 42, old: { name: 'Old' }, new: { name: 'Main stage' } } }, t), {
		category: 'room',
		message: 'Room settings changed',
		roomId: '42',
		roomName: 'Main stage'
	})
	assert.equal(describeActivity({ type: 'event.room.deleted', data: { object: '7', old: { name: 'Lounge' } } }, t).roomName, 'Lounge')
})

test('token, chat and user entries get readable messages', () => {
	assert.equal(describeActivity({ type: 'event.tokens.generate', data: { number: 1 } }, t).message, '1 access token created')
	assert.equal(describeActivity({ type: 'event.tokens.generate', data: { number: 25 } }, t).message, '25 access tokens created')
	assert.equal(describeActivity({ type: 'chat.event.updated', data: { new: { content: { type: 'deleted' } } } }, t).message, 'Chat message deleted')
	assert.equal(describeActivity({ type: 'chat.event.updated', data: { new: { content: { type: 'text' } } } }, t).message, 'Chat message edited')
	assert.deepEqual(describeActivity({ type: 'auth.user.banned', data: { object: 'abc' } }, t), {
		category: 'moderation',
		message: 'User banned',
		userId: 'abc'
	})
})

test('unknown action types fall back to a readable sentence', () => {
	assert.deepEqual(describeActivity({ type: 'poll.option.added', data: null }, t), {
		category: 'other',
		message: 'Poll option added'
	})
	assert.equal(getCategoryBadge('other', t).label, 'Log')
})

test('getActivityUserIds returns each user the entries are about once', () => {
	const entries = [
		{ type: 'auth.user.banned', data: { object: 'a' } },
		{ type: 'auth.user.silenced', data: { object: 'a' } },
		{ type: 'auth.user.traits.changed', data: { object: 'b' } },
		{ type: 'event.room.added', data: { object: 'room-1' } }
	]
	assert.deepEqual(getActivityUserIds(entries), ['a', 'b'])
})
