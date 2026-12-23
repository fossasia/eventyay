/**
 * Direct-message unread badge helpers and sidebar contract checks.
 * Run: node --test src/lib/unread-count.test.js
 */
import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { formatUnreadCount } from './unread-count.js'

const roomsSidebar = readFileSync(
	new URL('../components/RoomsSidebar.vue', import.meta.url),
	'utf8',
)
const organiserSidebar = readFileSync(
	new URL('../components/OrganiserSidebar.vue', import.meta.url),
	'utf8',
)

test('formatUnreadCount returns 0 for empty or non-positive counts', () => {
	assert.equal(formatUnreadCount(0), 0)
	assert.equal(formatUnreadCount(-3), 0)
	assert.equal(formatUnreadCount(null), 0)
	assert.equal(formatUnreadCount(undefined), 0)
})

test('formatUnreadCount returns exact count up to 99', () => {
	assert.equal(formatUnreadCount(1), 1)
	assert.equal(formatUnreadCount(42), 42)
	assert.equal(formatUnreadCount(99), 99)
})

test('formatUnreadCount caps counts above 99 at 99+', () => {
	assert.equal(formatUnreadCount(100), '99+')
	assert.equal(formatUnreadCount(250), '99+')
})

test('RoomsSidebar renders bold unread DM name and capped count badge without stretching badge', () => {
	assert.match(roomsSidebar, /span\.dm-name \{\{ getDMChannelName\(channel\) \}\}/)
	assert.match(roomsSidebar, /span\.notifications\(v-if="getUnreadCount\(channel\.id\)"\) \{\{ getUnreadBadge\(channel\.id\) \}\}/)
	assert.match(roomsSidebar, /getUnreadBadge\(channelId\)\s*\{\s*return formatUnreadCount\(this\.getUnreadCount\(channelId\)\)/)
	assert.match(roomsSidebar, /> span:last-child:not\(\.notifications\), > \.dm-name/)
	assert.match(roomsSidebar, /&\.nav-sub-link--dm\.unread > \.dm-name\s+font-weight: 600/)
})

test('OrganiserSidebar renders bold unread DM name and capped count badge with pill styles', () => {
	assert.match(organiserSidebar, /span\.dm-name \{\{ getDMChannelName\(channel\) \}\}/)
	assert.match(organiserSidebar, /span\.notifications\(v-if="getUnreadCount\(channel\.id\)"\) \{\{ getUnreadBadge\(channel\.id\) \}\}/)
	assert.match(organiserSidebar, /getUnreadBadge\(channelId\)\s*\{\s*return formatUnreadCount\(this\.getUnreadCount\(channelId\)\)/)
	assert.match(organiserSidebar, /> span:last-child:not\(\.notifications\), > \.dm-name/)
	assert.match(organiserSidebar, /&\.nav-link-dm\.unread > \.dm-name\s+font-weight: 600/)
	assert.match(organiserSidebar, /\.notifications\s+margin-left: 6px\s+background-color: #2185d0/)
})
