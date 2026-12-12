export const DEFAULT_PLATFORM_NAME = 'eventyay'
export const DEFAULT_PLATFORM_ICON = 'eventyay-logo.svg'

const LOCALE_ALIASES = {
	ja: 'ja-jp',
	'ja-jp': 'ja',
	fa: 'fa-ir',
	'fa-ir': 'fa',
	ua: 'uk',
	uk: 'ua',
}

export function normalizeLocaleCode(code) {
	return String(code || '').trim().toLowerCase().replaceAll('_', '-')
}

export function buildLocaleCandidates(code) {
	const normalized = normalizeLocaleCode(code)
	if (!normalized) return []
	const candidates = [normalized]
	const alias = LOCALE_ALIASES[normalized]
	if (alias && !candidates.includes(alias)) {
		candidates.push(alias)
	}
	if (normalized.includes('-')) {
		const base = normalized.split('-')[0]
		if (base && !candidates.includes(base)) {
			candidates.push(base)
		}
	}
	return candidates
}

export function resolvePlatformName(branding, locale) {
	const fallback = String(branding?.fallbackName || '').trim() || DEFAULT_PLATFORM_NAME
	const rawTranslations = branding?.translations
	const normalizedMap = {}

	if (rawTranslations && typeof rawTranslations === 'object') {
		for (const [code, value] of Object.entries(rawTranslations)) {
			if (typeof value !== 'string') continue
			const normCode = normalizeLocaleCode(code)
			const text = value.trim()
			if (normCode && text && !normalizedMap[normCode]) {
				normalizedMap[normCode] = text
			}
		}
	}

	if (Object.keys(normalizedMap).length === 0) {
		return String(branding?.name || '').trim() || fallback
	}

	const defaultLanguage = normalizeLocaleCode(branding?.defaultLanguage || 'en') || 'en'
	for (const candidate of buildLocaleCandidates(locale || defaultLanguage)) {
		if (normalizedMap[candidate]) {
			return normalizedMap[candidate]
		}
	}

	for (const candidate of buildLocaleCandidates(defaultLanguage)) {
		if (normalizedMap[candidate]) {
			return normalizedMap[candidate]
		}
	}

	if (normalizedMap.en) {
		return normalizedMap.en
	}

	return fallback
}

export function resolvePlatformIconUrl(branding, basePath = '') {
	const configured = String(branding?.iconUrl || '').trim()
	if (configured) {
		return configured
	}
	const normalizedBase = String(basePath || '').trim()
	if (!normalizedBase || normalizedBase === '/') {
		return `/${DEFAULT_PLATFORM_ICON}`
	}
	const trimmedBase = normalizedBase.endsWith('/') ? normalizedBase.slice(0, -1) : normalizedBase
	return `${trimmedBase}/${DEFAULT_PLATFORM_ICON}`
}

export function formatVideoDocumentTitle(eventTitle, roomName, platformName) {
	const brand = String(platformName || '').trim() || DEFAULT_PLATFORM_NAME
	const eventPart = String(eventTitle || '').trim()
	const roomPart = String(roomName || '').trim()
	const parts = []
	if (eventPart) {
		parts.push(eventPart)
	}
	if (roomPart) {
		parts.push(roomPart)
	}
	if (parts.length === 0) {
		return brand
	}
	const prefix = parts.join(' | ')
	if (prefix === brand) {
		return brand
	}
	return `${prefix} :: ${brand}`
}
