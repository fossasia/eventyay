/**
 * Regression checks for schedule filter URLs.
 * Run: node --test src/filterUrl.test.js
 */
import test from 'node:test'
import assert from 'node:assert/strict'
import {
	matchesFilterItem,
	parseScheduleFiltersFromUrl,
	serializeScheduleFiltersToUrl,
} from './filterUrl.js'

function collidingRooms () {
	return [
		{ id: 1, value: 1, label: '101', selected: false },
		{ id: 101, value: 101, label: 'Main Hall', selected: false },
	]
}

function selectedAfterReload (url, allRooms) {
	parseScheduleFiltersFromUrl(`https://example.org${url}`, { allRooms })
	return allRooms.map(room => room.selected)
}

test('room named like another room ID round-trips to exactly that room', () => {
	const allRooms = collidingRooms()
	const url = serializeScheduleFiltersToUrl('https://example.org/schedule', {
		filteredRooms: [allRooms[0]],
		allRooms,
	})
	assert.equal(url, '/schedule?room=1-101')
	assert.deepEqual(selectedAfterReload(url, collidingRooms()), [true, false])
})

test('legacy ?room=101 selects the room named 101, not the room with ID 101', () => {
	assert.deepEqual(
		selectedAfterReload('/schedule?room=101', collidingRooms()),
		[true, false],
	)
})

test('room whose ID matches another room name round-trips to exactly that room', () => {
	const allRooms = collidingRooms()
	const url = serializeScheduleFiltersToUrl('https://example.org/schedule', {
		filteredRooms: [allRooms[1]],
		allRooms,
	})
	assert.equal(url, '/schedule?room=main-hall')
	assert.deepEqual(selectedAfterReload(url, collidingRooms()), [false, true])
})

test('both colliding rooms round-trip when both are selected', () => {
	const allRooms = collidingRooms()
	const url = serializeScheduleFiltersToUrl('https://example.org/schedule', {
		filteredRooms: allRooms,
		allRooms,
	})
	assert.equal(url, '/schedule?room=1-101&room=main-hall')
	assert.deepEqual(selectedAfterReload(url, collidingRooms()), [true, true])
})

test('slug-only label match outranks an ID match', () => {
	const allRooms = [
		{ id: 1, value: 1, label: '101!', selected: false },
		{ id: 101, value: 101, label: 'Main Hall', selected: false },
	]
	assert.deepEqual(
		selectedAfterReload('/schedule?room=101', allRooms),
		[true, false],
	)
})

test('ID-only link still works when no label matches it', () => {
	const allRooms = [
		{ id: 101, value: 101, label: 'Main Hall', selected: false },
		{ id: 2, value: 2, label: 'Annex', selected: false },
	]
	assert.deepEqual(
		selectedAfterReload('/schedule?room=101', allRooms),
		[true, false],
	)
})

test('raw label match outranks another item slug-only match', () => {
	const items = [
		{ id: 1, value: 1, label: 'AI & ML' },
		{ id: 2, value: 2, label: 'ai-ml' },
	]
	assert.equal(matchesFilterItem(items[0], 'ai-ml', items), false)
	assert.equal(matchesFilterItem(items[1], 'ai-ml', items), true)
})
