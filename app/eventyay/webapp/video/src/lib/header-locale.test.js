/**
 * Header locale selection shared with the start page.
 * Run: node --test src/lib/header-locale.test.js
 */
import test from 'node:test'
import assert from 'node:assert/strict'
import {
	applyTextDirection,
	directionLanguage,
	headerDateLocale,
	namesWithLiveTitle,
	pickEventTitle,
	titleLocale,
} from './header-locale.js'

const lines = {
	en: {start: 'Monday, 15 June, 2026 11:30'},
	'en-us': {start: 'Monday, 15 June, 2026 11:30 a.m.'},
	de: {start: 'Montag, 15 Juni, 2026 11:30'},
}

test('regional English keeps its own clock format', () => {
	assert.equal(headerDateLocale('en-us', lines), 'en-us')
	assert.equal(headerDateLocale('en', lines), 'en')
})

test('unlinked content language selects the event title', () => {
	const names = {en: 'Summer fair', de: 'Sommerfest', 'en-us': 'Summer fair US'}
	const locale = titleLocale({
		requestedLanguage: 'en',
		eventLanguage: 'de',
		linked: false,
		eventLocales: ['en', 'de', 'en-us'],
	})
	assert.equal(locale, 'de')
	assert.equal(pickEventTitle(names, locale), 'Sommerfest')
	assert.equal(headerDateLocale('en', lines), 'en')
})

test('a linked language outside the event locales uses the event default', () => {
	const locale = titleLocale({
		requestedLanguage: 'fr',
		eventLanguage: 'de',
		eventLocale: 'en',
		linked: true,
		eventLocales: ['en', 'de'],
	})
	assert.equal(locale, 'en')
})

test('an unlinked language keeps the event content language', () => {
	const locale = titleLocale({
		requestedLanguage: 'fr',
		eventLanguage: 'de',
		eventLocale: 'en',
		linked: false,
		eventLocales: ['en', 'de'],
	})
	assert.equal(locale, 'de')
})

test('direction follows the catalog that loaded, including an English fallback', () => {
	assert.equal(directionLanguage('ar', 'ar'), 'ar')
	assert.equal(directionLanguage('en', 'ar'), 'en')
	assert.equal(directionLanguage('en', 'en-us'), 'en-us')
})

test('linked languages use the requested regional locale for the title', () => {
	const names = {en: 'Summer fair', 'en-us': 'Summer fair US'}
	const locale = titleLocale({
		requestedLanguage: 'en-us',
		eventLanguage: 'en',
		linked: true,
		eventLocales: ['en', 'en-us'],
	})
	assert.equal(locale, 'en-us')
	assert.equal(pickEventTitle(names, locale), 'Summer fair US')
})

test('a saved title replaces only the language that was showing', () => {
	const names = namesWithLiveTitle(
		{en: 'Summer fair', de: 'Sommerfest'},
		{liveTitle: 'Updated fair', loadedTitle: 'Summer fair', language: 'en'},
	)
	assert.equal(names.en, 'Updated fair')
	assert.equal(names.de, 'Sommerfest')
})

test('document direction follows an RTL locale and clears on the next LTR locale', () => {
	const classes = new Set()
	const root = {
		dir: '',
		lang: '',
		classList: {
			toggle(name, on) {
				if (on) classes.add(name)
				else classes.delete(name)
			},
		},
	}
	applyTextDirection('ar', ['ar', 'fa-ir', 'he'], root)
	assert.equal(root.dir, 'rtl')
	assert.equal(root.lang, 'ar')
	assert.equal(classes.has('rtl'), true)

	applyTextDirection('en-us', ['ar', 'fa-ir', 'he'], root)
	assert.equal(root.dir, 'ltr')
	assert.equal(root.lang, 'en-us')
	assert.equal(classes.has('rtl'), false)
})
