/**
 * Chat mention autocomplete helpers.
 * Run: node --test src/lib/chat-mentions.test.js
 */
import test from 'node:test'
import assert from 'node:assert/strict'
import {
	filterMentionCandidates,
	getMentionMatch,
	mergeMentionCandidates,
} from './chat-mentions.js'

test('getMentionMatch detects @ at start, after whitespace, and after punctuation', () => {
	assert.deepEqual(getMentionMatch('@'), { index: 0, search: '' })
	assert.deepEqual(getMentionMatch('@ali'), { index: 0, search: 'ali' })
	assert.deepEqual(getMentionMatch('hello @alice'), { index: 6, search: 'alice' })
	assert.deepEqual(getMentionMatch('hello @Alice Smith'), { index: 6, search: 'Alice Smith' })
	assert.deepEqual(getMentionMatch('(@bob'), { index: 1, search: 'bob' })
	assert.deepEqual(getMentionMatch('hi, @bob'), { index: 4, search: 'bob' })
})

test('getMentionMatch ignores email addresses and stop characters', () => {
	assert.equal(getMentionMatch('user@example.com'), null)
	assert.equal(getMentionMatch('user@example'), null)
	assert.equal(getMentionMatch('@alice!'), null)
	assert.equal(getMentionMatch('hello world'), null)
	assert.equal(getMentionMatch(''), null)
})

test('filterMentionCandidates excludes deleted, banned, and unnamed users', () => {
	const users = [
		{ id: '1', profile: { display_name: 'Charlie' } },
		{ id: '2', profile: { display_name: 'Alice' } },
		{ id: '3', deleted: true, profile: { display_name: 'Deleted Alice' } },
		{ id: '4', moderation_state: 'banned', profile: { display_name: 'Banned Alice' } },
		{ id: '5', profile: { display_name: '   ' } },
		{ id: '6', profile: {} },
		null,
	]
	assert.deepEqual(
		filterMentionCandidates(users, '').map(user => user.id),
		['2', '1']
	)
	assert.deepEqual(
		filterMentionCandidates(users, '  ali ').map(user => user.id),
		['2']
	)
})

test('mergeMentionCandidates preserves order and deduplicates by stringified id', () => {
	const primary = [
		{ id: 1, profile: { display_name: 'Alice' } },
		{ id: '2', profile: { display_name: 'Bob' } },
	]
	const secondary = [
		{ id: '1', profile: { display_name: 'Alice Duplicate' } },
		{ id: '3', profile: { display_name: 'Charlie' } },
	]
	assert.deepEqual(
		mergeMentionCandidates(primary, secondary).map(user => user.profile.display_name),
		['Alice', 'Bob', 'Charlie']
	)
})
