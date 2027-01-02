import test from 'node:test'
import assert from 'node:assert/strict'
import { interpretationRoomLink } from './interpretation-room-link.js'

const origin = 'https://example.org'

test('open the selected room even when the dashboard URL specifies Services', () => {
	const base = '/video/plugins/org/event/interpretation/'
	assert.equal(interpretationRoomLink(base, 42, origin), origin + base + '?room=42')
	const dashboard = origin + base + '?lang=de&panel=services&room=5#services'
	assert.equal(interpretationRoomLink(dashboard, '42', origin), origin + base + '?lang=de&room=42')
})

test('do not link unsaved rooms, a missing plugin or another origin', () => {
	assert.equal(interpretationRoomLink('/dashboard/', null, origin), null)
	assert.equal(interpretationRoomLink('/missing-url-registration/', 42, origin), null)
	assert.equal(interpretationRoomLink('//other.example/', 42, origin), null)
})
