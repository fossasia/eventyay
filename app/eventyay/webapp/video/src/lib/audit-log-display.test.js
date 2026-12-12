import test from 'node:test'
import assert from 'node:assert/strict'
import { auditUserLabel, changedKeys, describeAuditEntry, humanizeType, latestEntries } from './audit-log-display.js'

// Minimal i18next-like translator: interpolates {{var}} placeholders.
const t = (key, params = {}) => key.replace(/{{(\w+)}}/g, (_, name) => String(params[name]))
const localize = value => (typeof value === 'string' ? value : value?.en || '')
const describe = (entry, extra = {}) => describeAuditEntry(entry, { t, localize, ...extra })

const room = (overrides = {}) => ({
	id: 1,
	name: { en: 'Main Stage' },
	description: { en: '' },
	picture: null,
	force_join: false,
	pretalx_id: 0,
	trait_grants: {},
	module_config: [{ type: 'livestream.native', config: { hls_url: '********' } }],
	sorting_priority: 1,
	...overrides
})

test('room creation uses the localized room name', () => {
	const result = describe({ type: 'event.room.added', data: { object: '1', new: room() } })
	assert.equal(result.category, 'room')
	assert.equal(result.categoryLabel, 'Room')
	assert.equal(result.reference, 'Main Stage')
	assert.equal(result.message, 'Created room “Main Stage”')
})

test('room rename is described as a rename', () => {
	const result = describe({
		type: 'event.room.updated',
		data: { object: '1', old: room({ name: { en: 'Mian Stage' } }), new: room() }
	})
	assert.equal(result.reference, 'Main Stage')
	assert.equal(result.message, 'Renamed room “Mian Stage” to “Main Stage”')
})

test('room update lists changed settings without values', () => {
	const result = describe({
		type: 'event.room.updated',
		data: {
			object: '1',
			old: room(),
			new: room({ force_join: true, module_config: [{ type: 'chat.native', config: {} }], unknown_internal: 'x' })
		}
	})
	assert.equal(result.message, 'Updated room settings: Content modules, Auto-join, 1 other settings')
	assert.ok(!result.message.includes('chat.native'))
	assert.ok(!result.message.includes('{'))
})

test('room deletion and missing names fall back gracefully', () => {
	assert.equal(describe({ type: 'event.room.deleted', data: { object: '1', old: room() } }).message, 'Deleted room “Main Stage”')
	const anonymous = describe({ type: 'event.room.deleted', data: { object: '99' } })
	assert.equal(anonymous.message, 'Deleted a room')
	assert.equal(anonymous.reference, '')
	// The current room name is used when the payload has none.
	assert.equal(describe({ type: 'event.room.deleted', data: { object: '7' } }, { roomNames: { 7: 'Hall B' } }).reference, 'Hall B')
})

test('room reorder resolves names when every room is known', () => {
	const entry = { type: 'event.room.reorder', data: { id_list: ['2', '1'] } }
	const known = describe(entry, { roomNames: { 1: 'Main Stage', 2: 'Expo' } })
	assert.equal(known.reference, '2 rooms')
	assert.equal(known.message, 'Changed the room order: Expo → Main Stage')
	assert.equal(describe(entry, { roomNames: { 1: 'Main Stage' } }).message, 'Changed the room order')
})

test('event update lists changed settings and hides secrets', () => {
	const result = describe({
		type: 'event.updated',
		data: {
			old: { title: 'Conf', timezone: 'UTC', conftool_password: 'old-secret', locale: 'en' },
			new: { title: 'Conf 2026', timezone: 'Europe/Berlin', conftool_password: 'new-secret', locale: 'en' }
		}
	})
	assert.equal(result.category, 'event')
	assert.equal(result.message, 'Updated event settings: Title, Time zone, ConfTool integration')
	assert.ok(!result.message.includes('secret'))
	assert.equal(describe({ type: 'event.updated', data: {} }).message, 'Updated event settings')
})

test('token generation shows counts only', () => {
	const result = describe({ type: 'event.tokens.generate', data: { number: 25, days: 7, traits: ['vip'], long: false } })
	assert.equal(result.category, 'access')
	assert.equal(result.message, 'Generated 25 access tokens valid for 7 days')
	assert.ok(!result.message.includes('vip'))
})

test('user moderation uses resolved user names', () => {
	const entry = { type: 'auth.user.banned', data: { object: 'abc' } }
	const resolved = describe(entry, { userNames: { abc: 'Jane Doe' } })
	assert.equal(resolved.category, 'moderation')
	assert.equal(resolved.message, 'Banned user')
	assert.equal(resolved.reference, 'Jane Doe')
	assert.equal(describe(entry).reference, '')
	for (const type of ['deleted', 'silenced', 'reactivated', 'blocked', 'unblocked']) {
		assert.equal(describe({ type: `auth.user.${type}`, data: { object: 'abc' } }).category, 'moderation')
	}
})

test('user profile and trait changes are readable', () => {
	assert.equal(describe({ type: 'auth.user.traits.changed', data: { object: 'u', old: [], new: ['x'] } }).message, 'Updated user traits')
	assert.equal(describe({ type: 'auth.user.profile.changed', data: { object: 'u', is_admin: true } }).message, 'Updated a user profile as an administrator')
	assert.equal(describe({ type: 'chat.event.updated', data: { object: 1, by_same_user: false } }).message, 'Moderated a chat message')
})

test('unknown types get a safe humanized fallback', () => {
	const result = describe({ type: 'event.poll_results.exported', data: { secret: 'x' } })
	assert.equal(result.category, 'other')
	assert.equal(result.categoryLabel, 'Activity')
	assert.equal(result.message, 'Poll results exported')
	assert.equal(result.reference, '')
	assert.equal(describe({ type: '', data: null }).message, 'Unknown activity')
	assert.equal(describe(null).message, 'Unknown activity')
	assert.equal(humanizeType('auth.user.something_new'), 'User something new')
})

test('user label falls back without exposing ids', () => {
	assert.equal(auditUserLabel({ id: 'uuid', profile: { display_name: ' Ana ' } }, t), 'Ana')
	assert.equal(auditUserLabel({ id: 'uuid', profile: {} }, t), 'Unnamed user')
	assert.equal(auditUserLabel(null, t), 'System')
})

test('latestEntries returns at most 10 entries, newest first', () => {
	const entries = Array.from({ length: 15 }, (_, i) => ({
		id: i + 1,
		timestamp: new Date(Date.UTC(2026, 0, 1, 0, i)).toISOString()
	}))
	const latest = latestEntries([...entries.slice(7), ...entries.slice(0, 7)], 10)
	assert.equal(latest.length, 10)
	assert.deepEqual(latest.map(e => e.id), [15, 14, 13, 12, 11, 10, 9, 8, 7, 6])
	assert.deepEqual(latestEntries(null), [])
	// Same timestamp: higher id first.
	const tie = latestEntries([{ id: 1, timestamp: '2026-01-01T00:00:00Z' }, { id: 2, timestamp: '2026-01-01T00:00:00Z' }])
	assert.deepEqual(tie.map(e => e.id), [2, 1])
})

test('changedKeys compares top-level values', () => {
	assert.deepEqual(changedKeys({ a: 1, b: { c: 1 } }, { a: 1, b: { c: 2 }, d: 3 }), ['b', 'd'])
	assert.deepEqual(changedKeys(null, { a: 1 }), [])
})
