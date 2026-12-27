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
			img.navbar-brand-icon(:src="platformIconUrl", :alt="platformName")
			span.brand-text(dir="auto") {{ platformName }}
		a.nav-view-event(
			v-if="showDashboardLink",
			:href="dashboardUrl",
			:title="dashboardLabel",
			:aria-label="dashboardLabel"
		)
			i.fa.fa-tachometer(aria-hidden="true")
			span {{ dashboardLabel }}
		a.nav-view-event(
			v-if="showPublicVideoLink",
			:href="publicVideoUrl",
			:title="publicVideoLabel",
			target="_blank",
			rel="noopener noreferrer",
			@click="onViewPublicVideo"
		)
			i.fa.fa-eye(aria-hidden="true")
			span {{ publicVideoLabel }}
	.nav-actions
		.admin-session-actions(v-if="showAdminModeEnd")
			button.admin-mode-btn.admin-mode-btn--end(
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
		notification-settings-menu(v-if="showUser")
		.user-section(v-if="showUser")
			.user-menu(ref="userMenuEl")
				button.user-profile(
					type="button",
					:class="{open: profileMenuOpen}",
					:aria-label="userMenuLabel",
					:aria-expanded="String(profileMenuOpen)",
					aria-haspopup="menu",
					@click.stop="toggleProfileMenu"
				)
					i.fa.fa-user(aria-hidden="true")
					span.display-name(v-if="isAnonymous") {{ $t('anonymous') }}
					span.display-name(v-else-if="navAccountLabel") {{ navAccountLabel }}
					i.fa.fa-caret-down(aria-hidden="true")
				transition(name="dropdown-reveal")
					.profile-dropdown(v-if="profileMenuOpen", role="menu", @click.stop)
						.profile-dropdown-body
							template(v-for="item in menuItems", :key="item.key")
								hr(v-if="item.separatorBefore")
								a.menu-item(:href="getItemHref(item)", role="menuitem", @click.prevent="onMenuItem(item)")
									i(:class="item.icon", aria-hidden="true")
									span.menu-item-label {{ item.label }}
</template>
<script setup>
import { ref, computed, onMounted, onBeforeUnmount } from 'vue'
import { jwtDecode } from 'jwt-decode'
import { useStore } from 'vuex'
import { useRouter } from 'vue-router'
import config from 'config'
import i18n from 'i18n'
import { resolveLanguageOptions } from 'locales'
import { platformBaseUrl } from 'lib/urls'
import NotificationSettingsMenu from 'components/notifications/NotificationSettingsMenu'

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

const PROFILE_MENU_ITEM_DEFS = [
	{ key: 'dashboard', icon: 'fa fa-tachometer', externalPath: 'common/' },
	{ key: 'orders', icon: 'fa fa-shopping-cart', externalPath: 'common/orders/' },
	{ key: 'sessions', icon: 'fa fa-sticky-note-o', externalPath: 'common/sessions/' },
	{ key: 'events', icon: 'fa fa-calendar', externalPath: 'common/events/' },
	{ key: 'organizers', icon: 'fa fa-users', externalPath: 'common/organizers/' },
	{ key: 'account', icon: 'fa fa-user-circle', externalPath: 'common/account/', separatorBefore: true },
	{ key: 'editProfile', icon: 'fa fa-id-card-o', action: 'editProfile', ticketOnly: true },
	{ key: 'adminMode', icon: 'fa fa-id-card', action: 'startAdminSession', adminModeInactiveOnly: true },
	{ key: 'admin', icon: 'fa fa-cog', externalPath: 'admin/', staffSessionOnly: true },
	{ key: 'logout', icon: 'fa fa-sign-out', action: 'logout', separatorBefore: true }
]

function shortUserLabel(name) {
	const trimmed = (name || '').trim()
	if (!trimmed) return ''
	const first = trimmed.split(/\s+/)[0]
	if (first.length > 11) return `${first.slice(0, 11)}…`
	return first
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

const isAnonymous = computed(() => Object.keys(user.value.profile || {}).length === 0)
// Personas not linked to an account cannot use Account > Public profile, so they edit it inside Video.
const isTicketOnlyAttendee = computed(() => user.value?.has_account === false)
const isPlatformAuthenticated = computed(() => {
	if (typeof window !== 'undefined' && window.eventyay?.isAuthenticated != null) {
		return Boolean(window.eventyay.isAuthenticated)
	}
	return !isAnonymous.value
})
const showDashboardLink = computed(() => props.showUser && isPlatformAuthenticated.value)
const dashboardUrl = computed(() => {
	if (typeof window !== 'undefined' && window.eventyay?.dashboardUrl) {
		return window.eventyay.dashboardUrl
	}
	return '/common/'
})
const platformName = computed(() => {
	if (typeof window === 'undefined' || !window.eventyay) return 'eventyay'
	const names = window.eventyay.platformNames
	if (names && typeof names === 'object') {
		const activeLocale = String(currentLanguage.value || '').toLowerCase()
		const defaultLocale = String(window.eventyay.platformDefaultLocale || 'en').toLowerCase()
		const candidates = []
		for (const code of [activeLocale, defaultLocale]) {
			if (!code) continue
			candidates.push(code)
			if (code.includes('-')) candidates.push(code.split('-')[0])
			if (code.includes('_')) candidates.push(code.split('_')[0])
		}
		for (const key of candidates) {
			if (names[key]) return String(names[key])
		}
		const firstConfigured = Object.values(names).find(Boolean)
		if (firstConfigured) return String(firstConfigured)
	}
	if (window.eventyay.platformName) {
		return String(window.eventyay.platformName)
	}
	return 'eventyay'
})
const platformIconUrl = computed(() => {
	if (typeof window !== 'undefined' && window.eventyay?.platformIconUrl) {
		return String(window.eventyay.platformIconUrl)
	}
	return '/eventyay-logo.svg'
})

const navAccountLabel = computed(() => {
	if (isAnonymous.value) return ''
	const fromPersona = (user.value?.account_name || '').trim()
	if (fromPersona) return shortUserLabel(fromPersona)
	const rawUid = tokenPayload.value?.uid
	const personaUid = typeof rawUid === 'string' && rawUid.endsWith(':orga') ? rawUid.slice(0, -5) : (rawUid || '')
	const sessionToken = (window.eventyay?.accountToken || '').trim()
	const sessionMatchesPersona = !personaUid || (
		sessionToken && personaUid.toUpperCase() === sessionToken.toUpperCase()
	)
	if (sessionMatchesPersona) {
		const injected = (window.eventyay?.accountName || '').trim()
		if (injected) return shortUserLabel(injected)
		const label = (window.eventyay?.accountLabel || '').trim()
		if (label) return label
	}
	return shortUserLabel(user.value?.profile?.display_name || '')
})

const showDjangoAdmin = computed(() => {
	return Boolean(window.eventyay?.isStaff && window.eventyay?.hasStaffSession)
})

const pluginLinks = computed(() => {
	const links = window.eventyay?.profileMenuLinks
	return Array.isArray(links) ? links : []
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
const userMenuLabel = computed(() => {
	userLocale.value
	const label = isAnonymous.value ? i18n.t('anonymous') : navAccountLabel.value
	return label ? `${i18n.t('User menu')} - ${label}` : i18n.t('User menu')
})
const menuItems = computed(() => {
	userLocale.value
	const labels = {
		dashboard: i18n.t('Dashboard'),
		orders: i18n.t('My Orders'),
		sessions: i18n.t('My Sessions'),
		events: i18n.t('My Events'),
		organizers: i18n.t('Organizers'),
		account: i18n.t('Account'),
		editProfile: i18n.t('Edit profile'),
		adminMode: i18n.t('Admin mode'),
		admin: i18n.t('Admin'),
		logout: i18n.t('Logout'),
	}
	const items = []
	for (const item of PROFILE_MENU_ITEM_DEFS) {
		if (item.staffSessionOnly && !showDjangoAdmin.value) continue
		if (item.adminOnly && !isAdminMode.value) continue
		if (item.adminModeInactiveOnly && !showAdminModeStart.value) continue
		if (item.ticketOnly && !isTicketOnlyAttendee.value) continue
		if (item.key === 'organizers') {
			pluginLinks.value.forEach((link, index) => {
				if (!link || !link.href || !link.label) return
				const iconName = typeof link.icon === 'string' && link.icon.startsWith('fa-') ? link.icon : 'fa-link'
				items.push({
					key: `plugin-${index}`,
					label: link.label,
					href: link.href,
					icon: `fa ${iconName}`
				})
			})
		}
		items.push({
			...item,
			label: labels[item.key]
		})
	}
	return items
})
const dashboardLabel = computed(() => {
	userLocale.value
	return i18n.t('Dashboard')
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
	return platformBaseUrl(config?.basePath)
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
function logoutUrl() {
	const back = window.location.pathname + window.location.search
	return `${buildBaseSansVideo()}common/logout/?back=${encodeURIComponent(back)}`
}
function logout() {
	localStorage.removeItem('token')
	localStorage.removeItem('clientId')
	window.location.href = logoutUrl()
}
function onMenuItem(item) {
	if (item.action === 'logout') {
		logout()
		closeProfileMenu()
		return
	}
	if (item.action === 'editProfile') {
		store.commit('setProfileEditorOpen', true)
		closeProfileMenu()
		return
	}
	if (item.action === 'startAdminSession') {
		startAdminSession()
		closeProfileMenu()
		return
	}
	if (item.href) {
		window.location.assign(item.href)
		closeProfileMenu()
		return
	}
	if (item.route) {
		router.push(item.route).catch(() => {})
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
	if (item.action === 'logout') return logoutUrl()
	if (item.action === 'editProfile') return '#edit-profile'
	if (item.action === 'startAdminSession') return '#admin-mode'
	if (item.href) return item.href
	if (item.route) return router.resolve(item.route).href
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
			background: transparent
			border: none
			padding: 15px
			margin: 0
			margin-inline-start: 2px
			min-height: 50px
			height: 50px
			box-sizing: border-box
			display: inline-flex
			align-items: center
			justify-content: center
			gap: 0.25em
			font: inherit
			font-weight: normal
			font-size: 14px
			line-height: 20px
			color: #f8f9fa
			cursor: pointer
			white-space: nowrap
			border-radius: 0
			text-decoration: none
			i.fa
				color: #f8f9fa
				line-height: 1
			&:hover, &:focus, &:active
				background: transparent
				color: #fff
				text-decoration: none
				i.fa
					color: #fff
			&.admin-mode-btn--end
				background: #db2828
				color: #fff
				i.fa
					color: #fff
				&:hover, &:focus, &:active
					background: #db2828
					color: #fff
	.left
		display: flex
		align-items: center
		gap: 2px
		position: relative
		.navbar-toggle-sidebar
			appearance: none
			background: transparent
			background-color: transparent
			border: none
			padding: 7px 9px
			margin: 1px 0 0 0
			color: #fff
			font-size: 14px
			display: inline-flex
			align-items: center
			justify-content: center
			cursor: pointer
			-webkit-tap-highlight-color: transparent
			outline: none
			box-shadow: none
			border-radius: 0
			transition: color 0.15s ease
			&:hover, &:focus, &:active
				background: transparent
				background-color: transparent
				color: rgba(255, 255, 255, 0.8)
				outline: none
				box-shadow: none
			&:focus-visible
				outline: 2px solid #fff
				outline-offset: 2px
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
				max-width: 120px
				object-fit: contain
				margin-top: 0
				margin-inline-end: 0.2em
			.brand-text
				font-size: 20px
				font-weight: 500
				color: #f8f9fa
				line-height: 1.2
				letter-spacing: normal
				max-width: 220px
				overflow: hidden
				text-overflow: ellipsis
				white-space: nowrap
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
		align-items: stretch
		align-self: stretch
		position: relative
	.user-menu
		position: relative
		display: flex
		align-items: stretch
	.user-profile
		appearance: none
		background: transparent
		border: 1px solid transparent
		display: inline-flex
		align-items: center
		gap: 6px
		box-sizing: border-box
		height: 50px
		padding: 0 16px
		border-radius: var(--size-border-radius, 0.25rem)
		color: var(--app-bar-text)
		font: inherit
		font-size: 14px
		font-weight: 500
		line-height: 20px
		cursor: pointer
		transition: color 0.15s ease-in-out
		&:hover, &:focus-visible
			color: #fff
		&:focus-visible
			outline: 2px solid var(--clr-primary, #2185d0)
			outline-offset: -2px
		.fa
			color: inherit
		&.open .fa-caret-down
			transform: rotate(180deg)
		.fa-caret-down
			margin-left: 6px
			font-size: 12px
			transition: transform 0.15s ease-in-out
		.display-name
			font-size: inherit
			font-weight: 500
			max-width: 140px
			overflow: hidden
			text-overflow: ellipsis
			white-space: nowrap
	.logout-btn
		appearance: none
		background: none
		border: none
		padding: 8px 12px
		cursor: pointer
		color: var(--app-bar-text)
		display: flex
		align-items: center
		justify-content: center
		border-radius: 4px
		transition: background-color 0.2s, color 0.2s
		&:hover
			background-color: rgba(0, 0, 0, 0.1)
			color: var(--clr-danger)
		&:focus-visible
			outline: 2px solid var(--clr-primary)
		i
			font-size: 18px
	.user-section
		.profile-dropdown
			position: absolute
			top: calc(100% + 8px)
			right: 0
			min-width: 160px
			max-width: 400px
			width: max-content
			overflow: visible
			background: white
			color: var(--clr-primary, var(--color-primary, #2185d0))
			border: 1px solid var(--color-grey-lighter, #e9ecef)
			border-radius: var(--size-border-radius, 0.25rem)
			box-shadow: var(--shadow-light, 0 0 6px 1px rgb(0 0 0 / 0.1))
			padding: 0
			margin: 0
			z-index: 120
			font-size: 15px
			font-weight: 400
			user-select: none
			.profile-dropdown-body
				max-height: 50vh
				overflow-y: auto
				overscroll-behavior: contain
				border-radius: inherit
			hr
				width: 100%
				margin: 4px 0 0
				padding-bottom: 4px
				border: none
				border-top: 1px solid var(--color-border, #ced4da)
			.menu-item
				appearance: none
				background: none
				border: none
				width: 100%
				box-sizing: border-box
				display: flex
				align-items: center
				gap: 8px
				text-align: left
				padding: 8px 18px
				min-height: 0
				line-height: 1.25
				cursor: pointer
				color: var(--clr-primary, var(--color-primary, #2185d0))
				font: inherit
				font-size: 15px
				font-weight: 400
				text-decoration: none
				white-space: nowrap
				transition: color 0.15s ease-in-out, background-color 0.15s ease-in-out
				i
					flex: 0 0 auto
					width: 1.1em
					text-align: center
					color: inherit
				&:hover, &:focus-visible
					background: var(--clr-primary, var(--color-primary, #2185d0))
					color: #fff
					text-decoration: none
				&:focus-visible
					outline: none
				.menu-item-label
					flex: 1 1 auto
					min-width: 0
					white-space: nowrap
					text-overflow: ellipsis
					overflow: hidden
			.menu-item-parent
				position: relative
			.submenu-caret
				margin-left: auto
				width: 0
				height: 0
				border-top: 5px solid transparent
				border-bottom: 5px solid transparent
				border-left: 6px solid currentColor
				opacity: 0.75
			.profile-submenu
				position: absolute
				top: 0
				right: 100%
				left: auto
				margin-right: 8px
				min-width: 160px
				max-width: 400px
				width: auto
				background: white
				color: #495057
				border: 1px solid #e9ecef
				border-radius: var(--size-border-radius, 0.25rem)
				box-shadow: var(--shadow-light, 0 0 6px 1px rgb(0 0 0 / 0.1))
				padding: 0
				z-index: 121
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
			font-size: 13px
			span
				display: none
		.user-profile .display-name
			max-width: 90px

@media (max-width: 767px)
	.c-app-bar
		height: 50px
		padding: 0 8px 0 4px
		.left
			gap: 0
			min-width: 0
			flex: 1 1 auto
			overflow: hidden
			.navbar-brand
				margin-right: 6px
				margin-left: 0
				padding: 0
				min-width: 0
				flex: 0 1 auto
				overflow: hidden
				img
					height: 28px
					max-width: 80px
					flex-shrink: 0
				.brand-text
					min-width: 0
					max-width: 110px
		.nav-actions
			gap: 2px
			flex-shrink: 0
		.language-toggle
			padding: 0 6px
			gap: 3px
			font-size: 13px
		.user-profile
			padding: 0 8px
			gap: 4px
			.display-name
				display: none
			.fa-caret-down
				margin-left: 0
		.language-dropdown
			right: 4px
			max-width: calc(100vw - 12px)
		.user-section
			.profile-dropdown
				right: 4px
				max-width: calc(100vw - 12px)
				.profile-submenu
					position: static
					right: auto
					top: auto
					margin: 4px 0 4px 12px
					box-shadow: none
					border: 1px solid #e9ecef
					border-left: 3px solid var(--clr-primary, #2185d0)

@media (max-width: 480px)
	.c-app-bar
		.left .navbar-brand .brand-text
			display: none

#app.override-sidebar-collapse .c-app-bar
	border-bottom: none
	.bunt-icon-button
		visibility: hidden
</style>
