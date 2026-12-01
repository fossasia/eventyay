<template lang="pug">
.c-app-bar
	.left
		button.navbar-toggle-sidebar.navbar-toggle(
			v-if="showActions",
			type="button",
			@click.stop="$emit('toggleSidebar')",
			:aria-label="toggleNavigationLabel"
		)
			i.fa.fa-bars.fa-lg(aria-hidden="true")
		a.navbar-brand(:href="platformHomeUrl", :class="{anonymous: isAnonymous}")
			img(src="/eventyay-logo.svg", alt="eventyay")
			span.brand-text eventyay
		a.nav-view-event(
			v-if="showPublicVideoLink",
			:href="publicVideoUrl",
			:title="publicVideoLabel",
			@click="onViewPublicVideo"
		)
			i.fa.fa-eye(aria-hidden="true")
			span {{ publicVideoLabel }}
	.nav-actions
		.admin-session-actions(v-if="showAdminModeStart || showAdminModeEnd")
			button.admin-mode-btn(
				v-if="showAdminModeStart"
				type="button"
				@click="startAdminSession"
				:aria-label="$t('Admin mode')"
			)
				i.fa.fa-id-card(aria-hidden="true")
				span {{ $t('Admin mode') }}
			button.admin-mode-btn.admin-mode-btn--end(
				v-if="showAdminModeEnd"
				type="button"
				@click="endAdminSession"
				:aria-label="$t('End admin session')"
			)
				i.fa.fa-id-card(aria-hidden="true")
				span {{ $t('End admin session') }}
		.language-menu(v-if="languages.length", ref="languageMenuEl")
			button.language-toggle(
				type="button"
				:aria-label="languageToggleLabel"
				:aria-expanded="String(languageMenuOpen)"
				aria-haspopup="menu"
				:class="{open: languageMenuOpen}"
				@click.stop="toggleLanguageMenu"
			)
				i.fa.fa-globe(aria-hidden="true")
				span.current-locale(aria-hidden="true") {{ currentLanguageCode }}
				span.sr-only {{ currentLanguageLabel }}
				i.fa.fa-caret-down(aria-hidden="true")
			transition(name="dropdown-reveal")
				.language-dropdown(v-if="languageMenuOpen", role="menu")
					button.language-option(
						v-for="option in languages"
						:key="option.code"
						type="button"
						role="menuitem"
						:class="{active: option.code === currentLanguage}"
						@click="selectLanguage(option.code)"
					) {{ option.nativeLabel }}
		.user-section.navbar-top-links(v-if="showUser")
			.nav-item
				details#profile-dropdown.dropdown.fix-height(ref="userMenuEl", :open="profileMenuOpen || undefined")
					summary.header-nav(
						:aria-label="userMenuAriaLabel",
						:aria-expanded="String(profileMenuOpen)",
						aria-haspopup="menu",
						@click.prevent="toggleProfileMenu",
						@keydown.enter.prevent="toggleProfileMenu",
						@keydown.space.prevent="toggleProfileMenu"
					)
						i.fa.fa-user(aria-hidden="true")
						span.user-label.hidden-xs(aria-hidden="true") {{ accountDisplayLabel }}
						i.fa.fa-caret-down.hidden-xs(aria-hidden="true")
					transition(name="dropdown-reveal")
						.dropdown-content.dropdown-content-sw(v-if="profileMenuOpen", role="menu", @click.stop)
							.dropdown-items
								template(v-for="item in menuItems", :key="item.key")
									hr(v-if="item.separatorBefore")
									a.dropdown-item(
										:href="getItemHref(item)",
										role="menuitem",
										@click.prevent="onMenuItem(item)"
									)
										i(:class="item.iconClass", aria-hidden="true")
										| {{ item.label }}
</template>
<script setup>
import { ref, computed, onMounted, onBeforeUnmount } from 'vue'
import { jwtDecode } from 'jwt-decode'
import { useStore } from 'vuex'
import { useRouter } from 'vue-router'
import config from 'config'
import i18n from 'i18n'
import { resolveLanguageOptions } from 'locales'

const props = defineProps({
	showActions: {
		type: Boolean,
		default: true
	},
	showUser: {
		type: Boolean,
		default: false
	}
})

const ICON_CLASSES = {
	dashboard: 'fa fa-tachometer',
	orders: 'fa fa-shopping-cart',
	sessions: 'fa fa-sticky-note-o',
	events: 'fa fa-calendar',
	organizers: 'fa fa-users',
	account: 'fa fa-user-circle',
	admin: 'fa fa-cog',
	logout: 'fa fa-sign-out',
}

const emit = defineEmits(['toggleSidebar'])

const store = useStore()
const router = useRouter()

const user = computed(() => store.state.user)
const world = computed(() => store.state.world)
const token = computed(() => store.state.token)

function decodeTokenPayload(rawToken) {
	if (!rawToken) return null
	try {
		return jwtDecode(rawToken)
	} catch (error) {
		if (process.env.NODE_ENV === 'development') {
			console.error('Failed to decode JWT token:', error)
		}
		return null
	}
}

const tokenPayload = computed(() => decodeTokenPayload(token.value || localStorage.getItem('token')))

const isAdminMode = computed(() => {
	if (typeof window !== 'undefined' && window.eventyay?.hasStaffSession != null) {
		return Boolean(window.eventyay.hasStaffSession)
	}
	const decoded = tokenPayload.value
	return Array.isArray(decoded?.traits) && decoded.traits.includes('admin')
})

const canStartStaffSession = computed(() => {
	if (typeof window !== 'undefined' && window.eventyay?.isStaff != null) {
		return Boolean(window.eventyay.isStaff)
	}
	const p = tokenPayload.value
	return p?.is_staff === true || p?.is_superuser === true
})

const isStaffSessionActive = isAdminMode

const isAdminRoute = computed(() => {
	const name = router.currentRoute.value?.name
	return typeof name === 'string' && (name.startsWith('admin') || name === 'organizer' || name === 'room:manage')
})

const hasOrganiserPermissions = computed(() => {
	return (
		isAdminMode.value ||
		store.getters.hasPermission('world:users.list') ||
		store.getters.hasPermission('world:update') ||
		store.getters.hasPermission('world:announce') ||
		store.getters.hasPermission('room:update') ||
		store.getters.hasPermission('world:kiosks.manage')
	)
})

const eventRouting = computed(() => store.getters.eventRouting)

const isOrganizerNavVisible = computed(() => {
	return isAdminRoute.value || Boolean(window.eventyay?.isOrganizerArea)
})

const showPublicVideoLink = computed(() => Boolean(window.eventyay?.isOrganizerArea))
const publicVideoUrl = computed(() => window.eventyay?.publicVideoUrl || '/')
const platformHomeUrl = computed(() => window.eventyay?.platformHomeUrl || '/')
const homeUrl = computed(() => window.eventyay?.homeUrl || null)
const ticketUrl = computed(() => window.eventyay?.ticketUrl || null)
const talkUrl = computed(() => window.eventyay?.talkUrl || null)
const videoUrl = computed(() => window.eventyay?.videoUrl || router.resolve({ name: 'organizer' }).href)

const publicEventUrl = computed(() => {
	if (window.eventyay?.eventUrl) {
		return window.eventyay.eventUrl
	}
	const { organizer, event } = eventRouting.value || {}
	if (organizer && event) {
		const base = buildBaseSansVideo()
		return `${base}${organizer}/${event}/`
	}
	return buildBaseSansVideo()
})

const showAdminModeStart = computed(() => {
	return canStartStaffSession.value && !isStaffSessionActive.value
})

const showAdminModeEnd = computed(() => {
	return isStaffSessionActive.value
})

const isAnonymous = computed(() => Object.keys(user.value?.profile || {}).length === 0)

const accountDisplayLabel = computed(() => {
	userLocale.value
	const injectedLabel = typeof window !== 'undefined' ? (window.eventyay?.userLabel || '') : ''
	if (injectedLabel) return injectedLabel
	if (user.value?.account_label) return user.value.account_label
	if (isAnonymous.value) return i18n.t('anonymous')
	return user.value?.profile?.display_name || i18n.t('anonymous')
})

const userMenuAriaLabel = computed(() => {
	userLocale.value
	return `${i18n.t('User menu')} - ${accountDisplayLabel.value}`
})

function buildMenuExternalHref(item) {
	const base = buildBaseSansVideo()
	return base + item.externalPath
}

const brandLogoUrl = computed(() => {
	const basePath = config?.basePath ?? ''
	if (!basePath || basePath === '/') {
		return '/eventyay-video-logo.png'
	}
	const normalized = basePath.endsWith('/') ? basePath.slice(0, -1) : basePath
	return `${normalized}/eventyay-video-logo.png`
})

const profileMenuOpen = ref(false)
const languageMenuOpen = ref(false)
const userLocale = computed(() => store.state.userLocale)
const menuItems = computed(() => {
	userLocale.value
	const pluginLinks = (typeof window !== 'undefined' && Array.isArray(window.eventyay?.userDashboardLinks))
		? window.eventyay.userDashboardLinks
			.filter(link => link && link.href && link.label)
			.map((link, index) => ({
				key: `plugin-${index}`,
				label: link.label,
				iconClass: link.icon || 'fa fa-link',
				externalUrl: link.href,
			}))
		: []

	const items = [
		{ key: 'dashboard', label: i18n.t('Dashboard'), iconClass: ICON_CLASSES.dashboard, externalPath: 'common/' },
		{ key: 'orders', label: i18n.t('My orders'), iconClass: ICON_CLASSES.orders, externalPath: 'common/orders/' },
		{ key: 'sessions', label: i18n.t('My sessions'), iconClass: ICON_CLASSES.sessions, externalPath: 'common/sessions/' },
		{ key: 'events', label: i18n.t('My events'), iconClass: ICON_CLASSES.events, externalPath: 'common/events/' },
		...pluginLinks,
		{ key: 'organizers', label: i18n.t('Organizers'), iconClass: ICON_CLASSES.organizers, externalPath: 'common/organizers/' },
		{ key: 'account', label: i18n.t('Account'), iconClass: ICON_CLASSES.account, externalPath: 'common/account/', separatorBefore: true },
	]
	if (isAdminMode.value) {
		items.push({ key: 'admin', label: i18n.t('Admin'), iconClass: ICON_CLASSES.admin, externalPath: 'admin/' })
	}
	items.push({ key: 'logout', label: i18n.t('Logout'), iconClass: ICON_CLASSES.logout, action: 'logout', separatorBefore: true })
	return items
})
const languageToggleLabel = computed(() => {
	userLocale.value
	return i18n.t('Language')
})
const toggleNavigationLabel = computed(() => {
	userLocale.value
	return i18n.t('Toggle navigation')
})
const publicVideoLabel = computed(() => {
	userLocale.value
	return i18n.t('View Public Video')
})
const userMenuEl = ref(null)
const languageMenuEl = ref(null)
const currentLanguage = computed(() => userLocale.value || i18n.resolvedLanguage || 'en')
const languages = computed(() => resolveLanguageOptions(config.locales))
const currentLanguageMeta = computed(() => {
	return languages.value.find(locale => locale.code === currentLanguage.value) || languages.value[0]
})
const currentLanguageCode = computed(() => {
	const code = (currentLanguage.value || 'en').slice(0, 2)
	return code.charAt(0).toUpperCase() + code.slice(1).toLowerCase()
})
const currentLanguageLabel = computed(() => currentLanguageMeta.value?.nativeLabel || currentLanguage.value)

function getCsrfToken() {
	if (typeof document === 'undefined') return null
	const match = document.cookie.match(/(?:eventyay_csrftoken|pretix_csrftoken|csrftoken)=([^;]+)/)
	return match ? decodeURIComponent(match[1]) : null
}

/** SPA path under config.basePath (e.g. rooms/foo or rooms/foo?tab=1) for video-access resume params */
function getVideoResumeParam() {
	const basePath = (config.basePath || '').replace(/\/$/, '')
	let full = router.currentRoute.value.fullPath || '/'
	const hashIdx = full.indexOf('#')
	if (hashIdx !== -1) full = full.slice(0, hashIdx)
	if (basePath && full.startsWith(basePath)) {
		full = full.slice(basePath.length) || '/'
	}
	if (full.startsWith('/')) full = full.slice(1)
	if (!full || full === '/') return ''
	return full
}

function videoAccessRefreshPath() {
	const { organizer, event } = eventRouting.value || {}
	if (!organizer || !event) return null
	const base = `/common/event/${encodeURIComponent(organizer)}/${encodeURIComponent(event)}/video-access/`
	const resume = getVideoResumeParam()
	if (!resume) return base
	const q = resume.indexOf('?')
	const pathPart = (q === -1 ? resume : resume.slice(0, q)).replace(/^\/+/, '')
	const queryPart = q === -1 ? '' : resume.slice(q + 1)
	const params = new URLSearchParams()
	if (pathPart) params.set('resume_path', pathPart)
	if (queryPart) params.set('resume_query', queryPart)
	const qs = params.toString()
	return qs ? `${base}?${qs}` : base
}

function getNextUrl() {
	if (window.eventyay?.isOrganizerArea) {
		return window.location.pathname + window.location.search + window.location.hash
	}
	return videoAccessRefreshPath() || (window.location.pathname + window.location.search + window.location.hash)
}

function onViewPublicVideo() {
	try {
		sessionStorage.setItem('video_auth_mode', 'organizer')
		localStorage.removeItem('token')
	} catch (error) {
		console.error('Failed to prepare public video view', error)
	}
}

function startAdminSession() {
	const nextUrl = getNextUrl()
	const action = new URL('control/sudo/', buildBaseSansVideo()).href
	const form = document.createElement('form')
	form.method = 'POST'
	form.action = `${action}?next=${encodeURIComponent(nextUrl)}`
	const csrf = getCsrfToken()
	if (csrf) {
		const input = document.createElement('input')
		input.type = 'hidden'
		input.name = 'csrfmiddlewaretoken'
		input.value = csrf
		form.appendChild(input)
	}
	document.body.appendChild(form)
	form.submit()
}

function endAdminSession() {
	const nextUrl = getNextUrl()
	const action = new URL('control/sudo/stop/', buildBaseSansVideo()).href
	window.location.href = `${action}?next=${encodeURIComponent(nextUrl)}`
}

function buildBaseSansVideo() {
	const { protocol, host } = window.location
	const basePath = config?.basePath ?? ''
	if (!basePath) {
		return `${protocol}//${host}/`
	}
	const segments = basePath.split('/').filter(Boolean)
	const videoIndex = segments.lastIndexOf('video')
	if (videoIndex === -1) {
		return `${protocol}//${host}/`
	}
	const prefixEnd = Math.max(0, videoIndex - 2)
	const prefixSegments = segments.slice(0, prefixEnd)
	const prefix =
		prefixSegments.length > 0
			? `/${prefixSegments.join('/')}/`
			: '/'
	return `${protocol}//${host}${prefix}`
}
function toggleProfileMenu() {
	profileMenuOpen.value = !profileMenuOpen.value
	if (profileMenuOpen.value) languageMenuOpen.value = false
}
function closeProfileMenu() {
	profileMenuOpen.value = false
}
function toggleLanguageMenu() {
	languageMenuOpen.value = !languageMenuOpen.value
	if (languageMenuOpen.value) profileMenuOpen.value = false
}
function closeLanguageMenu() {
	languageMenuOpen.value = false
}
async function selectLanguage(locale) {
	closeLanguageMenu()
	if (locale === currentLanguage.value) return
	try {
		await store.dispatch('updateUserLocale', locale)
	} catch (error) {
		console.error('Failed to change interface language', error)
	}
}
function logout() {
	localStorage.removeItem('token')
	localStorage.removeItem('clientId')
	const back = `${window.location.pathname}${window.location.search}`
	const logoutUrl = `${buildBaseSansVideo()}common/logout/?back=${encodeURIComponent(back)}`
	window.location.href = logoutUrl
}
function onMenuItem(item) {
	if (item.action === 'logout') {
		logout()
		closeProfileMenu()
		return
	}
	if (item.route) {
		router.push(item.route).catch(() => {})
		closeProfileMenu()
		return
	}
	if (item.externalUrl) {
		window.location.assign(item.externalUrl)
		closeProfileMenu()
		return
	}
	if (item.externalPath) {
		try {
			window.location.assign(buildMenuExternalHref(item))
		} catch (e) {
			window.location.assign('/' + item.externalPath)
		}
		closeProfileMenu()
		return
	}
	try {
		const base = buildBaseSansVideo()
		window.location.assign(base)
	} catch (e) {
		router.push('/').catch(() => {})
	}
	closeProfileMenu()
}

function getItemHref(item) {
	if (item.action === 'logout') {
		const back = typeof window !== 'undefined' ? `${window.location.pathname}${window.location.search}` : ''
		return `${buildBaseSansVideo()}common/logout/?back=${encodeURIComponent(back)}`
	}
	if (item.route) return router.resolve(item.route).href
	if (item.externalUrl) return item.externalUrl
	if (item.externalPath) {
		try {
			return buildMenuExternalHref(item)
		} catch (e) {
			return '/' + item.externalPath
		}
	}
	return '#'
}

function handleClickOutside(e) {
	if (profileMenuOpen.value) {
		const el = userMenuEl.value
		if (el && !el.contains(e.target)) closeProfileMenu()
	}
	if (languageMenuOpen.value) {
		const el = languageMenuEl.value
		if (el && !el.contains(e.target)) closeLanguageMenu()
	}
}
function handleGlobalKeydown(e) {
	if (e.key === 'Escape') {
		if (profileMenuOpen.value) closeProfileMenu()
		if (languageMenuOpen.value) closeLanguageMenu()
	}
}

onMounted(() => {
	if (!document.querySelector('link[href*="font-awesome"]')) {
		const link = document.createElement('link')
		link.rel = 'stylesheet'
		link.href = 'https://cdnjs.cloudflare.com/ajax/libs/font-awesome/4.7.0/css/font-awesome.min.css'
		document.head.appendChild(link)
	}
	document.addEventListener('click', handleClickOutside)
	document.addEventListener('keydown', handleGlobalKeydown)
})

onBeforeUnmount(() => {
	document.removeEventListener('click', handleClickOutside)
	document.removeEventListener('keydown', handleGlobalKeydown)
})
</script>
<style lang="stylus">
.c-app-bar
	--app-bar-background: var(--clr-navigation-background, var(--color-header-background, var(--clr-primary)))
	--app-bar-text: var(--clr-navigation-text-primary, var(--color-header-text, #fff))
	position: fixed
	top: 0
	left: 0
	right: 0
	height: 50px
	display: flex
	align-items: center
	justify-content: space-between
	padding: 0 12px 0 8px
	font-size: 14px
	font-weight: 400
	background-color: var(--app-bar-background)
	white-space: nowrap
	overflow: visible
	z-index: 120
	.bunt-icon-button
		icon-button-style(color: var(--app-bar-text), style: clear)
	.nav-actions
		display: flex
		align-items: center
		align-self: stretch
		gap: 4px
		margin-left: auto
	.language-menu
		position: relative
		align-self: stretch
		display: flex
		align-items: stretch
	.language-toggle
		appearance: none
		background: none
		border: none
		padding: 0 12px
		margin: 0
		min-height: 50px
		display: inline-flex
		align-items: center
		gap: 6px
		font: inherit
		font-size: 14px
		color: var(--app-bar-text)
		cursor: pointer
		transition: color 0.15s ease-in-out, opacity 0.15s ease-in-out
		&:hover, &:focus-visible, &.open
			color: #ffffff
		&:focus-visible
			outline: 2px solid var(--clr-primary, #2185d0)
			outline-offset: -2px
		&.open .fa-caret-down
			transform: rotate(180deg)
		.current-locale
			font-weight: 500
			letter-spacing: 0.02em
		.fa-caret-down
			font-size: 12px
			transition: transform 0.15s ease-in-out
	.language-dropdown
		position: absolute
		top: calc(100% + 2px)
		right: 0
		min-width: 160px
		max-width: 400px
		width: max-content
		max-height: 400px
		overflow-y: auto
		overscroll-behavior: contain
		background: white
		color: #495057
		border: 1px solid #e9ecef
		border-radius: var(--size-border-radius, 0.25rem)
		box-shadow: var(--shadow-light, 0 0 6px 1px rgb(0 0 0 / 0.1))
		z-index: 120
		padding: 0
		font-size: 15px
		user-select: none
		&::before,
		&::after
			position: absolute
			display: inline-block
			content: " "
		&::before
			top: -16px
			right: 12px
			border: 8px solid transparent
			border-bottom-color: rgb(27 31 35 / 0.15)
		&::after
			top: -14px
			right: 13px
			border: 7px solid transparent
			border-bottom-color: white
	.language-option
		appearance: none
		background: none
		border: none
		display: flex
		align-items: center
		width: 100%
		box-sizing: border-box
		text-align: left
		padding: 8px 18px
		min-height: 0
		height: auto
		line-height: 1.25
		font: inherit
		font-size: 15px
		font-weight: 400
		overflow: hidden
		text-overflow: ellipsis
		white-space: nowrap
		color: var(--clr-primary, #2185d0)
		cursor: pointer
		text-decoration: none
		transition: color 0.15s ease-in-out, background-color 0.15s ease-in-out
		&:hover, &:focus-visible
			background-color: var(--clr-primary, #2185d0)
			color: #fff
			text-decoration: none
			outline: none
		&.active
			background-color: var(--clr-primary, #2185d0)
			color: #fff
			font-weight: 600
		&:first-child
			border-top-left-radius: var(--size-border-radius, 0.25rem)
			border-top-right-radius: var(--size-border-radius, 0.25rem)
		&:last-child
			border-bottom-left-radius: var(--size-border-radius, 0.25rem)
			border-bottom-right-radius: var(--size-border-radius, 0.25rem)
	.sr-only
		position: absolute
		width: 1px
		height: 1px
		padding: 0
		margin: -1px
		overflow: hidden
		clip: rect(0, 0, 0, 0)
		white-space: nowrap
		border: 0
	.admin-session-actions
		display: flex
		align-items: stretch
		align-self: stretch
		margin: 0 -2px
		min-height: 0
		.admin-mode-btn
			appearance: none
			background: none
			border: none
			padding: 0 12px
			margin: 0
			min-height: 50px
			height: 100%
			box-sizing: border-box
			display: inline-flex
			align-items: center
			justify-content: center
			gap: 8px
			font: inherit
			font-weight: 400
			font-size: 14px
			color: var(--app-bar-text)
			cursor: pointer
			white-space: nowrap
			border-radius: 0
			transition: background-color 0.15s ease-in-out, color 0.15s ease-in-out
			i.fa
				font-size: 15px
				opacity: 0.92
				line-height: 1
			&:hover
				background-color: rgba(0, 0, 0, 0.08)
				color: var(--app-bar-text)
			&:focus-visible
				outline: 2px solid var(--clr-primary)
				outline-offset: -2px
			&.admin-mode-btn--end
				background-color: var(--clr-danger, #d32f2f)
				color: #fff
				i.fa
					color: #fff
					opacity: 1
				&:hover
					background-color: #b71c1c
					color: #fff
				&:focus-visible
					outline: 2px solid #fff
					outline-offset: -2px
	.left
		display: flex
		align-items: center
		gap: 2px
		position: relative
		.navbar-toggle-sidebar
			appearance: none
			background: transparent !important
			background-color: transparent !important
			border: none !important
			padding: 7px 9px
			margin: 1px 0 0 0
			color: #fff
			font-size: 14px
			display: inline-flex
			align-items: center
			justify-content: center
			cursor: pointer
			-webkit-tap-highlight-color: transparent
			outline: none !important
			box-shadow: none !important
			border-radius: 0
			transition: color 0.15s ease
			&:hover, &:focus, &:active
				background: transparent !important
				background-color: transparent !important
				color: rgba(255, 255, 255, 0.8)
				outline: none !important
				box-shadow: none !important
			&:focus-visible
				outline: none !important
			.fa-bars
				font-size: 18px
				color: inherit
				line-height: 1
		.navbar-brand
			display: inline-flex
			align-items: center
			height: 50px
			padding: 5px 0
			margin-right: 16px
			margin-left: 2px
			font-size: 20px
			font-weight: 500
			line-height: inherit
			white-space: nowrap
			color: #f8f9fa
			text-decoration: none
			font-family: inherit
			&.anonymous
				pointer-events: none
			img
				display: inline-block
				vertical-align: middle
				height: 30px
				width: auto
				margin-top: 0
				margin-right: 0.2em
			.brand-text
				font-size: 20px
				font-weight: 500
				color: #f8f9fa
				line-height: 1
				letter-spacing: normal
			&:hover, &:focus
				color: #fff
				text-decoration: none
		.nav-view-event
			display: inline-flex
			align-items: center
			gap: 6px
			color: rgba(255, 255, 255, 0.9)
			font-size: 14px
			text-decoration: none
			padding: 0 12px
			height: 50px
			line-height: 50px
			margin-left: 8px
			font-weight: normal
			transition: color 0.15s ease
			.fa
				font-size: 14px
			&:hover, &:focus
				color: #ffffff
				text-decoration: none
	.user-section
		display: flex
		align-items: center
		align-self: stretch
		position: relative
		--navbar-link-color: var(--app-bar-text)
		--navbar-link-hover-color: #ffffff
		--dropdown-item-accent: var(--clr-primary, var(--color-primary, #2185d0))
		--dropdown-item-accent-contrast: #fff
		.nav-item
			display: flex
			align-items: center
			height: 50px
			margin-bottom: 0
		#profile-dropdown
			position: relative
			height: 50px
			display: flex
			align-items: center
			> summary
				list-style: none
				box-sizing: border-box
				padding: 16px
				min-height: 50px
				height: 50px
				display: inline-flex
				align-items: center
				gap: 6px
				font-size: 14px
				font-weight: 500
				line-height: 20px
				cursor: pointer
				background: transparent
				border: 1px solid transparent
				border-radius: var(--size-border-radius, 0.25rem)
				color: var(--app-bar-text, #f8f9fa)
				text-decoration: none
				transition: color 0.15s ease-in-out
				&::-webkit-details-marker,
				&::marker,
				&::before
					display: none
				i
					color: inherit
				i.fa-caret-down
					margin-left: 0
				&:hover, &:focus-visible
					color: #ffffff
				&:focus-visible
					outline: 2px solid var(--clr-primary, #2185d0)
					outline-offset: -2px
			.dropdown-content
				position: absolute
				top: 100%
				right: 0
				left: auto
				min-width: 160px
				max-width: 400px
				width: max-content
				overflow: visible
				padding: 0
				margin-top: 8px
				background: white
				color: var(--color-grey-dark, #495057)
				border: 1px solid var(--color-grey-lighter, #e9ecef)
				border-radius: var(--size-border-radius, 0.25rem)
				box-shadow: var(--shadow-light, 0 0 6px 1px rgb(0 0 0 / 0.1))
				z-index: 1200
				user-select: none
				&::before,
				&::after
					position: absolute
					display: inline-block
					content: " "
				&::before
					top: -16px
					right: 9px
					left: auto
					border: 8px solid transparent
					border-bottom-color: rgb(27 31 35 / 0.15)
				&::after
					top: -14px
					right: 10px
					left: auto
					border: 7px solid transparent
					border-bottom-color: white
				.dropdown-items
					max-height: calc(100vh - 64px)
					overflow-y: auto
					overscroll-behavior: contain
					border-radius: var(--size-border-radius, 0.25rem)
				.dropdown-item
					display: flex
					align-items: center
					gap: 8px
					padding: 8px 18px
					min-height: 0
					height: auto
					line-height: 1.25
					font-size: 15px
					font-weight: 400
					overflow: hidden
					text-overflow: ellipsis
					white-space: nowrap
					color: var(--dropdown-item-accent, var(--color-primary, #2185d0))
					text-decoration: none
					transition: color 0.15s ease-in-out, background-color 0.15s ease-in-out
					i
						flex-shrink: 0
						color: inherit
					&:hover, &:focus-visible
						background-color: var(--dropdown-item-accent, var(--color-primary, #2185d0))
						color: #fff
						text-decoration: none
						outline: none
						i
							color: #fff
					&:first-child
						border-top-left-radius: var(--size-border-radius, 0.25rem)
						border-top-right-radius: var(--size-border-radius, 0.25rem)
					&:last-child
						border-bottom-left-radius: var(--size-border-radius, 0.25rem)
						border-bottom-right-radius: var(--size-border-radius, 0.25rem)
				hr
					width: 100%
					margin-top: 4px
					margin-bottom: 0
					padding-bottom: 4px
					border: none
					border-top: 1px solid var(--color-border, #ced4da)

.dropdown-reveal-enter-active,
.dropdown-reveal-leave-active
	transition: opacity 120ms ease-out, transform 120ms ease-out
.dropdown-reveal-enter-from,
.dropdown-reveal-leave-to
	opacity: 0
	transform: translateY(-4px)


@media (max-width: 991px)
	.c-app-bar
		padding: 0 10px 0 6px
		.nav-view-event
			padding: 0 8px
			margin-left: 4px
			span
				display: none
		.admin-session-actions .admin-mode-btn
			padding: 0 8px
			span
				display: none
		.user-section #profile-dropdown > summary .user-label
			max-width: 90px
			overflow: hidden
			text-overflow: ellipsis
			white-space: nowrap

@media (max-width: 767px)
	.c-app-bar
		height: 50px
		padding: 0 8px 0 4px
		.left
			gap: 0
			.navbar-brand
				margin-right: 6px
				margin-left: 0
				padding: 0
				img
					height: 28px
		.nav-actions
			gap: 2px
		.language-toggle
			padding: 0 6px
			gap: 3px
			font-size: 13px
		.user-section
			#profile-dropdown > summary
				padding: 16px 10px
				.hidden-xs
					display: none !important
			#profile-dropdown .dropdown-content
				right: 4px
				max-width: calc(100vw - 12px)
		.language-dropdown
			right: 4px
			max-width: calc(100vw - 12px)

@media (max-width: 480px)
	.c-app-bar
		.left .navbar-brand .brand-text
			display: none

#app.override-sidebar-collapse .c-app-bar
	border-bottom: none
	.bunt-icon-button
		visibility: hidden
</style>
