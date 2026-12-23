/**
 * Unit tests for schedule filter URL parsing/serialization and locale matching.
 * Run: node --test src/filterUrl.test.js
 */
import test from 'node:test'
import assert from 'node:assert/strict'
import {
	localesMatch,
	matchesLanguageItem,
	parseScheduleFiltersFromUrl,
	serializeScheduleFiltersToUrl,
} from './filterUrl.js'

test('localesMatch keeps zh-hans and zh-hant distinct while preserving base fallback', () => {
	assert.equal(localesMatch('zh-hans', 'zh-hans'), true)
	assert.equal(localesMatch('zh-Hans', 'zh_hans'), true)
	assert.equal(localesMatch('zh-hant', 'zh-hant'), true)
	assert.equal(localesMatch('zh-hans', 'zh-hans-cn'), true)
	assert.equal(localesMatch('zh-hant', 'zh-hant-tw'), true)

	assert.equal(localesMatch('zh-hans', 'zh-hant'), false)
	assert.equal(localesMatch('zh-hant', 'zh-hans'), false)
	assert.equal(localesMatch('zh-hans-cn', 'zh-hant-tw'), false)

	assert.equal(localesMatch('en', 'en-us'), true)
	assert.equal(localesMatch('en-US', 'en'), true)
	assert.equal(localesMatch('en-us', 'en-gb'), false)
	assert.equal(localesMatch('pt-br', 'pt-pt'), false)
})

test('parseScheduleFiltersFromUrl selects only zh-hans when ?language=zh-hans is shared', () => {
	const allLanguages = [
		{ value: 'en', label: 'English', selected: false },
		{ value: 'zh-hans', label: '简体中文', selected: false },
		{ value: 'zh-hant', label: '繁體中文', selected: false },
	]

	const result = parseScheduleFiltersFromUrl('https://example.com/schedule/?language=zh-hans', {
		allLanguages,
	})

	assert.equal(result.hasFilters, true)
	assert.deepEqual(
		allLanguages.filter(l => l.selected).map(l => l.value),
		['zh-hans'],
	)

	const roundTrip = serializeScheduleFiltersToUrl('https://example.com/schedule/', {
		filteredLanguages: allLanguages.filter(l => l.selected),
	})
	assert.equal(roundTrip, '/schedule/?language=zh-hans')
})

test('parseScheduleFiltersFromUrl selects only zh-hant when ?language=zh-hant is shared', () => {
	const allLanguages = [
		{ value: 'zh', label: '中文', selected: false },
		{ value: 'zh-hans', label: '简体中文', selected: false },
		{ value: 'zh-hant', label: '繁體中文', selected: false },
	]

	parseScheduleFiltersFromUrl('https://example.com/schedule/?language=zh_Hant', {
		allLanguages,
	})

	assert.deepEqual(
		allLanguages.filter(l => l.selected).map(l => l.value),
		['zh-hant'],
	)
})

test('matchesLanguageItem preserves base-language fallback when no exact option exists', () => {
	const allLanguages = [
		{ value: 'en-us', label: 'English (United States)', selected: false },
		{ value: 'de', label: 'Deutsch', selected: false },
	]

	assert.equal(matchesLanguageItem(allLanguages[0], 'en', allLanguages), true)
	assert.equal(matchesLanguageItem(allLanguages[1], 'en', allLanguages), false)

	const withBaseAndRegion = [
		{ value: 'en', label: 'English', selected: false },
		{ value: 'en-us', label: 'English (United States)', selected: false },
	]
	assert.equal(matchesLanguageItem(withBaseAndRegion[0], 'en-us', withBaseAndRegion), false)
	assert.equal(matchesLanguageItem(withBaseAndRegion[1], 'en-us', withBaseAndRegion), true)
})
