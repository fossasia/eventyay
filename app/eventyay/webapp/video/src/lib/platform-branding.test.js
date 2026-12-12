/**
 * Platform branding resolution helpers for the Video SPA.
 * Run: node --test src/lib/platform-branding.test.js
 */
import test from 'node:test'
import assert from 'node:assert/strict'
import {
	DEFAULT_PLATFORM_NAME,
	formatVideoDocumentTitle,
	resolvePlatformIconUrl,
	resolvePlatformName,
} from './platform-branding.js'

test('resolvePlatformName falls back cleanly when branding is absent', () => {
	assert.equal(resolvePlatformName(null, 'en'), DEFAULT_PLATFORM_NAME)
	assert.equal(resolvePlatformName({ fallbackName: 'Eventyay Dev' }, 'en'), 'Eventyay Dev')
})

test('resolvePlatformName resolves exact, alias, base, and default locales including non-Latin scripts', () => {
	const branding = {
		name: 'Open Summit',
		defaultLanguage: 'en',
		fallbackName: 'Eventyay Dev',
		translations: {
			en: 'Open Summit',
			ar: 'قمة التقنية',
			'zh-hans': '开源峰会',
			'ja-jp': 'オープンサミット',
			de: 'Offener Gipfel',
		},
	}

	assert.equal(resolvePlatformName(branding, 'ar'), 'قمة التقنية')
	assert.equal(resolvePlatformName(branding, 'zh_Hans'), '开源峰会')
	assert.equal(resolvePlatformName(branding, 'ja'), 'オープンサミット')
	assert.equal(resolvePlatformName(branding, 'de-AT'), 'Offener Gipfel')
	assert.equal(resolvePlatformName(branding, 'fr'), 'Open Summit')
})

test('resolvePlatformName respects non-English defaultLanguage and falls back to fallbackName', () => {
	const branding = {
		name: 'Mon Sommet',
		defaultLanguage: 'de',
		fallbackName: 'Eventyay Dev',
		translations: {
			fr: 'Mon Sommet',
		},
	}

	assert.equal(resolvePlatformName(branding, 'fr'), 'Mon Sommet')
	assert.equal(resolvePlatformName(branding, 'es'), 'Eventyay Dev')
})

test('resolvePlatformIconUrl prefers configured iconUrl and otherwise resolves default icon path', () => {
	assert.equal(
		resolvePlatformIconUrl({ iconUrl: '/media/pub/_global/icon.svg' }, '/org/evt/video'),
		'/media/pub/_global/icon.svg'
	)
	assert.equal(resolvePlatformIconUrl(null, ''), '/eventyay-logo.svg')
	assert.equal(resolvePlatformIconUrl({}, '/org/evt/video/'), '/org/evt/video/eventyay-logo.svg')
})

test('formatVideoDocumentTitle retains localized platform name with event and room titles', () => {
	assert.equal(
		formatVideoDocumentTitle('Open Summit', '', 'Open Tech Hub'),
		'Open Summit :: Open Tech Hub'
	)
	assert.equal(
		formatVideoDocumentTitle('Open Summit', 'Main Stage', 'Open Tech Hub'),
		'Open Summit | Main Stage :: Open Tech Hub'
	)
	assert.equal(formatVideoDocumentTitle('', '', 'Open Tech Hub'), 'Open Tech Hub')
	assert.equal(formatVideoDocumentTitle('Open Tech Hub', '', 'Open Tech Hub'), 'Open Tech Hub')
})
