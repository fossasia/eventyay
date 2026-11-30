// TODO
// - icon button hover background on dark bg
import Color from 'color'
import kebabCase from 'lodash/kebabCase'
import config from 'config'

import { normal as normalBlend } from 'color-blend'

const blend = function(background, foreground) {
	const { r, g, b, a } = normalBlend({
		r: background.red(),
		g: background.green(),
		b: background.blue(),
		a: background.alpha()
	}, {
		r: foreground.red(),
		g: foreground.green(),
		b: foreground.blue(),
		a: foreground.alpha()
	})
	return Color({ r, g, b, alpha: a })
}

// returns first color with enough (>=4.5) contrast or failing that, the color with the highest contrast
// on background, alpha gets blended
const firstReadable = function(colors, background = '#FFF', threshold = 4.5) {
	background = Color(background)
	let best
	let bestContrast = 0
	for (let color of colors) {
		color = Color(color)
		const contrast = background.contrast(blend(background, color))
		if (contrast >= threshold) return color
		else if (contrast > bestContrast) {
			best = color
			bestContrast = contrast
		}
	}
	// console.warn('THEME COLOR HAS NOT ENOUGH CONTRAST', best.string(), 'on', background.string(), '=', bestContrast)
	return best
}

const CLR_PRIMARY_TEXT = {LIGHT: Color('rgba(33, 133, 208, 1)'), DARK: Color('rgba(255, 255, 255, 1)')}
const CLR_SECONDARY_TEXT = {LIGHT: Color('rgba(0, 0, 0, .54)'), DARK: Color('rgba(255, 255, 255, .7)')}
const CLR_SECONDARY_TEXT_FALLBACK = {LIGHT: Color('rgba(0, 0, 0, .74)'), DARK: Color('rgba(255, 255, 255, .9)')}
const CLR_DISABLED_TEXT = {LIGHT: Color('rgba(0, 0, 0, .38)'), DARK: Color('rgba(255, 255, 255, .5)')}
const CLR_DIVIDERS = {LIGHT: Color('rgba(255, 255, 255, .63)'), DARK: Color('rgba(255, 255, 255, .63)')}

const PLATFORM_SIDEBAR_BG = '#f8f8f8'

const DEFAULT_COLORS = {
	primary: '#2185d0',
	sidebar: PLATFORM_SIDEBAR_BG,
	bbb_background: '#ffffff',
	danger: '#d32f2f',
}

const resolveAssetPath = (relativePath) => {
	const basePath = config.basePath || ''
	if (!basePath || basePath === '/') {
		return `/${relativePath}`
	}
	const normalized = basePath.endsWith('/') ? basePath.slice(0, -1) : basePath
	return `${normalized}/${relativePath}`
}

const DEFAULT_LOGO = {
	url: resolveAssetPath('eventyay-video-logo.png'),
	fitToWidth: false
}

const DEFAULT_IDENTICONS = {
	style: 'identiheart'
}

function usesEventTheme() {
	// Organizer video management keeps the platform navbar and colours.
	// Event theme settings apply only on the public attendee video.
	return typeof window === 'undefined' || !window.eventyay?.isOrganizerArea
}

const configColors = usesEventTheme() ? (config.theme?.colors || DEFAULT_COLORS) : DEFAULT_COLORS

const themeConfig = {
	colors: configColors,
	logo: Object.assign({}, DEFAULT_LOGO, config.theme?.logo),
	streamOfflineImage: config.theme?.streamOfflineImage,
	identicons: Object.assign({}, DEFAULT_IDENTICONS, config.theme?.identicons),
	typography: usesEventTheme() ? (config.theme?.typography || null) : null,
}

const colors = {}
const themeVariables = {}
const appliedCssVariables = new Set()

function mergeColorConfig(colorValues = {}) {
	return {...DEFAULT_COLORS, ...colorValues}
}

function updateThemeVariables() {
	for (const key of Object.keys(themeVariables)) {
		delete themeVariables[key]
	}
	for (const [key, value] of Object.entries(colors)) {
		themeVariables[`--clr-${kebabCase(key)}`] = value.string()
	}

	const merged = mergeColorConfig(themeConfig.colors)
	themeVariables['--color-header-background'] = merged.header_background || merged.primary
	themeVariables['--color-header-text'] = merged.header_text || '#ffffff'
	if (merged.navigation_background) {
		themeVariables['--clr-navigation-background'] = merged.navigation_background
	}
	if (merged.navigation_text) {
		themeVariables['--clr-navigation-text-primary'] = merged.navigation_text
	}

	const typography = usesEventTheme() ? (themeConfig.typography || config.theme?.typography) : null
	if (typography?.font_family) {
		themeVariables['--font-family'] = typography.font_family
	}
	if (typography?.font_family_title) {
		themeVariables['--font-family-title'] = typography.font_family_title
	} else if (typography?.font_family) {
		themeVariables['--font-family-title'] = typography.font_family
	}

	// Match shared (server-rendered) dropdown tokens for consistent UI.
	themeVariables['--color-primary'] = colors.primary?.string() || DEFAULT_COLORS.primary
	themeVariables['--color-border'] = '#ced4da'
	themeVariables['--color-grey-lighter'] = '#e9ecef'
	themeVariables['--color-grey-dark'] = '#495057'
	themeVariables['--size-border-radius'] = '0.25rem'
	themeVariables['--shadow-lightest'] = '0 1px 2px rgb(0 0 0 / 0.24)'
	themeVariables['--shadow-lighter'] = '0 1px 3px rgb(0 0 0 / 0.12), var(--shadow-lightest)'
	themeVariables['--shadow-light'] = '0 0 6px 1px rgb(0 0 0 / 0.1), var(--shadow-lighter)'
}

function applyTypography(typography = {}) {
	if (!typography || typeof typography !== 'object') return
	themeConfig.typography = {...typography}

	if (typeof document === 'undefined' || !document.head) return

	if (typography.font_stylesheet) {
		let styleEl = document.head.querySelector('style[data-eventyay-event-font]')
		if (!styleEl) {
			styleEl = document.createElement('style')
			styleEl.dataset.eventyayEventFont = '1'
			document.head.appendChild(styleEl)
		}
		styleEl.textContent = typography.font_stylesheet
	}
}

function populateColorObjects(colorValues = {}) {
	const merged = mergeColorConfig(colorValues)
	if (!merged.sidebar) {
		merged.sidebar = PLATFORM_SIDEBAR_BG
	}

	for (const key of Object.keys(DEFAULT_COLORS)) {
		colors[key] = Color(merged[key])
	}

// modded colors
colors.primaryDarken15 = colors.primary.darken(0.15)
colors.primaryDarken20 = colors.primary.darken(0.20)
colors.primaryAlpha60 = colors.primary.alpha(0.6)
colors.primaryAlpha50 = colors.primary.alpha(0.5)
colors.primaryAlpha18 = colors.primary.alpha(0.18)
// TODO hack alpha via rgba(var(--three-numbers), .X)

// text on main background
// TODO support switching main background
colors.textPrimary = firstReadable([CLR_PRIMARY_TEXT.LIGHT, CLR_PRIMARY_TEXT.DARK])
colors.textSecondary = firstReadable([CLR_SECONDARY_TEXT.LIGHT, CLR_SECONDARY_TEXT.DARK])
colors.textDisabled = firstReadable([CLR_DISABLED_TEXT.LIGHT, CLR_DISABLED_TEXT.DARK])
colors.dividers = firstReadable([CLR_DIVIDERS.LIGHT, CLR_DIVIDERS.DARK])

// button + inputs
colors.inputPrimaryBg = colors.primary
colors.inputPrimaryFg = firstReadable([CLR_PRIMARY_TEXT.LIGHT, CLR_PRIMARY_TEXT.DARK], colors.primary)
colors.inputPrimaryBgDarken = colors.primary.darken(0.15)
// secondary inputs are transparent
colors.inputSecondaryFg = colors.primary
colors.inputSecondaryFgAlpha = colors.primary.alpha(0.08)
// Rooms sidebar and top navbar share navigation background colours from Common Settings.
if (colors.sidebar.luminosity() > 0.5) {
	colors.sidebarTextPrimary = merged.sidebar_text ? Color(merged.sidebar_text) : colors.primary
	colors.sidebarTextSecondary = merged.sidebar_text ? Color(merged.sidebar_text).alpha(0.7) : Color('rgba(0, 0, 0, 0.54)')
	colors.sidebarTextDisabled = merged.sidebar_text ? Color(merged.sidebar_text).alpha(0.4) : Color('rgba(0, 0, 0, 0.38)')
	colors.sidebarActiveBg = Color('#eeeeee')
	colors.sidebarHoverBg = Color('#eeeeee')
	colors.sidebarActiveFg = merged.sidebar_hover ? Color(merged.sidebar_hover) : colors.primary.darken(0.15)
	colors.sidebarHoverFg = merged.sidebar_hover ? Color(merged.sidebar_hover) : colors.primary.darken(0.15)
} else {
	colors.sidebarTextPrimary = merged.sidebar_text ? Color(merged.sidebar_text) : firstReadable([CLR_PRIMARY_TEXT.LIGHT, CLR_PRIMARY_TEXT.DARK], colors.sidebar)
	colors.sidebarTextSecondary = merged.sidebar_text ? Color(merged.sidebar_text).alpha(0.7) : firstReadable([CLR_SECONDARY_TEXT.LIGHT, CLR_SECONDARY_TEXT_FALLBACK.LIGHT, CLR_SECONDARY_TEXT.DARK, CLR_SECONDARY_TEXT_FALLBACK.DARK], colors.sidebar)
	colors.sidebarTextDisabled = merged.sidebar_text ? Color(merged.sidebar_text).alpha(0.4) : firstReadable([CLR_DISABLED_TEXT.LIGHT, CLR_DISABLED_TEXT.DARK], colors.sidebar)
	colors.sidebarActiveBg = firstReadable(['rgba(0, 0, 0, 0.08)', 'rgba(255, 255, 255, 0.4)'], colors.sidebar)
	colors.sidebarActiveFg = merged.sidebar_hover ? Color(merged.sidebar_hover) : firstReadable([CLR_PRIMARY_TEXT.LIGHT, CLR_PRIMARY_TEXT.DARK], colors.sidebar)
	colors.sidebarHoverBg = firstReadable(['rgba(0, 0, 0, 0.12)', 'rgba(255, 255, 255, 0.3)'], colors.sidebar)
	colors.sidebarHoverFg = merged.sidebar_hover ? Color(merged.sidebar_hover) : firstReadable([CLR_PRIMARY_TEXT.LIGHT, CLR_PRIMARY_TEXT.DARK], colors.sidebar)
}

	// TODO warn if contrast is failing

	updateThemeVariables()
}

function injectThemeVariables() {
	if (typeof window === 'undefined') return
	if (typeof document === 'undefined' || !document.documentElement) return

	for (const key of Array.from(appliedCssVariables)) {
		if (!Object.prototype.hasOwnProperty.call(themeVariables, key)) {
			document.documentElement.style.removeProperty(key)
			appliedCssVariables.delete(key)
		}
	}

	for (const [key, value] of Object.entries(themeVariables)) {
		document.documentElement.style.setProperty(key, value)
		appliedCssVariables.add(key)
	}
}

populateColorObjects(themeConfig.colors)
applyTypography(themeConfig.typography)
injectThemeVariables()

export default themeConfig
export { themeVariables, colors, DEFAULT_COLORS, DEFAULT_LOGO, DEFAULT_IDENTICONS }

export function computeForegroundColor(bgColor) {
	return firstReadable([CLR_PRIMARY_TEXT.LIGHT, CLR_PRIMARY_TEXT.DARK], bgColor)
}

export function computeForegroundSidebarColor(newColors) {
	if (!newColors) return
	populateColorObjects({...themeConfig.colors, ...newColors})
	injectThemeVariables()
}

function platformThemeData() {
	return {
		colors: DEFAULT_COLORS,
		logo: Object.assign({}, DEFAULT_LOGO, config.theme?.logo),
		streamOfflineImage: config.theme?.streamOfflineImage,
		identicons: Object.assign({}, DEFAULT_IDENTICONS, config.theme?.identicons),
		typography: null,
	}
}

export async function getThemeConfig() {
	if (!usesEventTheme()) {
		return platformThemeData()
	}
	// Fast path: if backend provided theme in injected config, just use it and avoid network 404 spam
	if (config.theme && (config.theme.colors || config.theme.logo || config.theme.typography)) {
		return {
			colors: config.theme.colors || configColors,
			logo: Object.assign({}, DEFAULT_LOGO, config.theme.logo),
			streamOfflineImage: config.theme.streamOfflineImage,
			identicons: Object.assign({}, DEFAULT_IDENTICONS, config.theme.identicons),
			typography: config.theme.typography,
		}
	}
	if (config.noThemeEndpoint) {
		return {
			colors: configColors,
			logo: Object.assign({}, DEFAULT_LOGO, config.theme?.logo),
			streamOfflineImage: config.theme?.streamOfflineImage,
			identicons: Object.assign({}, DEFAULT_IDENTICONS, config.theme?.identicons),
			typography: config.theme?.typography,
		}
	}
	if (!config.api?.base) {
		return {
			colors: configColors,
			logo: Object.assign({}, DEFAULT_LOGO, config.theme?.logo),
			streamOfflineImage: config.theme?.streamOfflineImage,
			identicons: Object.assign({}, DEFAULT_IDENTICONS, config.theme?.identicons),
			typography: config.theme?.typography,
		}
	}
	const themeUrl = config.api.base + 'theme'
	try {
		const response = await fetch(themeUrl, {
			method: 'GET',
			headers: { 'Content-Type': 'application/json' }
		})
		if (response.ok) {
			const data = await response.json()
			return {
				colors: data.colors || configColors,
				logo: Object.assign({}, DEFAULT_LOGO, data.logo),
				streamOfflineImage: data.streamOfflineImage,
				identicons: Object.assign({}, DEFAULT_IDENTICONS, data.identicons),
				typography: data.typography || config.theme?.typography,
			}
		} else {
			if (response.status !== 404) console.warn('Theme fetch failed', response.status, response.statusText)
			else console.info('Theme endpoint missing (404), using defaults')
		}
	} catch (e) {
		console.warn('Theme fetch error, using defaults', e)
	}
	return {
		colors: configColors,
		logo: Object.assign({}, DEFAULT_LOGO, config.theme?.logo),
		streamOfflineImage: config.theme?.streamOfflineImage,
		identicons: Object.assign({}, DEFAULT_IDENTICONS, config.theme?.identicons),
		typography: config.theme?.typography,
	}
}

export function applyThemeConfig(themeData = {}) {
	if (!usesEventTheme()) {
		themeData = platformThemeData()
		themeConfig.typography = null
		if (typeof document !== 'undefined' && document.head) {
			document.head.querySelector('style[data-eventyay-event-font]')?.remove()
		}
	}
	const mergedColors = mergeColorConfig(themeData.colors ?? themeConfig.colors)
	if (!mergedColors.sidebar) {
		mergedColors.sidebar = PLATFORM_SIDEBAR_BG
	}
	themeConfig.colors = mergedColors

	const logoSource = themeData.logo ?? themeConfig.logo ?? {}
	themeConfig.logo = {...DEFAULT_LOGO, ...logoSource}

	if (Object.prototype.hasOwnProperty.call(themeData, 'streamOfflineImage')) {
		themeConfig.streamOfflineImage = themeData.streamOfflineImage
	} else if (themeConfig.streamOfflineImage === undefined) {
		themeConfig.streamOfflineImage = null
	}

	const identiconSource = themeData.identicons ?? themeConfig.identicons ?? {}
	themeConfig.identicons = {...DEFAULT_IDENTICONS, ...identiconSource}

	if (themeData.typography) {
		applyTypography(themeData.typography)
	}

	populateColorObjects(themeConfig.colors)
	injectThemeVariables()
}

export async function loadThemeConfig() {
	const themeData = await getThemeConfig()
	applyThemeConfig(themeData)
	return themeData
}
