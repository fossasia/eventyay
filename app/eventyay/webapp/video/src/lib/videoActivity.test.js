import test from 'node:test'
import assert from 'node:assert/strict'
import { buildActivityRows, describeActivity, getActivityUserIds, getCategoryBadge } from './videoActivity.js'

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

const rowOptions = (overrides = {}) => ({
	t,
	localize: value => (typeof value === 'object' && value ? value.en : value || ''),
	formatTime: timestamp => `at ${timestamp}`,
	rooms: [{ id: 2, name: { en: 'Main Hall' } }],
	usersById: { u1: { id: 'u1', profile: { display_name: 'Alex Rivera' } } },
	canEditRooms: true,
	canViewUsers: true,
	...overrides
})

test('buildActivityRows links references the organizer may open', () => {
	const entries = [
		{ id: 1, timestamp: 't1', user: { profile: { display_name: 'Demo Organizer' } }, type: 'event.room.updated', data: { object: 2, new: { name: 'Old name' } } },
		{ id: 2, timestamp: 't2', user: null, type: 'auth.user.silenced', data: { object: 'u1' } }
	]
	const [room, user] = buildActivityRows(entries, rowOptions())

	assert.deepEqual(room, {
		id: 1,
		when: 'at t1',
		userName: 'Demo Organizer',
		category: 'room',
		badge: { icon: 'mdi-door-open', label: 'Room' },
		message: 'Room settings changed',
		reference: 'Main Hall',
		link: { name: 'admin:rooms:item', params: { roomId: 2 } }
	})
	assert.equal(user.userName, '-')
	assert.equal(user.reference, 'Alex Rivera')
	assert.deepEqual(user.link, { name: 'admin:user', params: { userId: 'u1' } })
})

test('buildActivityRows shows references as text without the permission to open them', () => {
	const entries = [
		{ id: 1, timestamp: 't1', type: 'event.room.updated', data: { object: 2 } },
		{ id: 2, timestamp: 't2', type: 'auth.user.banned', data: { object: 'u1' } }
	]
	const rows = buildActivityRows(entries, rowOptions({ canEditRooms: false, canViewUsers: false }))

	assert.deepEqual(rows.map(row => [row.reference, row.link]), [['Main Hall', null], ['Alex Rivera', null]])
})

test('buildActivityRows keeps the name of deleted rooms and skips unknown users', () => {
	const entries = [
		{ id: 1, timestamp: 't1', type: 'event.room.deleted', data: { object: 9, old: { name: 'Lounge' } } },
		{ id: 2, timestamp: 't2', type: 'auth.user.banned', data: { object: 'gone' } },
		{ id: 3, timestamp: 't3', type: 'event.updated', data: {} }
	]
	const rows = buildActivityRows(entries, rowOptions())

	assert.deepEqual(rows.map(row => [row.reference, row.link]), [['Lounge', null], [null, null], [null, null]])
})
