<template lang="pug">
.c-speakers-list(v-scrollbar.y="", :class="{'is-embedded': featuredOnly}")
	h3#featured-speakers-heading(v-if="featuredOnly") {{ t.featured_speakers }}
	.speakers-toolbar(v-if="!hideToolbar && !featuredOnly")
		.search-box
			svg.search-icon(viewBox="0 0 24 24", fill="none", stroke="currentColor", stroke-width="2")
				circle(cx="11", cy="11", r="8")
				line(x1="21", y1="21", x2="16.65", y2="16.65")
			input.search-input(v-model="searchQuery", :placeholder="t.search_speakers")
			button.search-clear(v-if="searchQuery", @click="searchQuery = ''")
				svg(viewBox="0 0 24 24", fill="none", stroke="currentColor", stroke-width="2")
					path(d="M18 6L6 18M6 6l12 12")
		button.filter-btn.mobile-toggle-btn.mobile-filter-toggle(
			@click="toggleMobileFilters",
			:class="{'active': mobileFiltersOpen || hasActiveFilters}",
			:aria-expanded="mobileFiltersOpen ? 'true' : 'false'",
			:aria-label="t.filters")
			svg.filter-icon(viewBox="0 0 24 24", fill="none", stroke="currentColor", stroke-width="2")
				line(x1="4" y1="6" x2="20" y2="6")
				line(x1="7" y1="12" x2="17" y2="12")
				line(x1="10" y1="18" x2="14" y2="18")
			span.btn-label {{ t.filters }}
			span.mobile-toggle-badge(v-if="hasActiveFilters")
		.toolbar-filters(:class="{'open': mobileFiltersOpen}", ref="mobileFiltersPanel")
			.filter-group(v-if="availableLanguages.length > 1")
				.dropdown-wrapper
					button.filter-btn(@click="toggleDropdown('language')", :class="{'active': selectedLanguages.length}")
						svg.filter-icon(viewBox="0 0 24 24", fill="none", stroke="currentColor", stroke-width="2", stroke-linecap="round", stroke-linejoin="round", aria-hidden="true")
							circle(cx="12", cy="12", r="10")
							line(x1="2", y1="12", x2="22", y2="12")
							path(d="M12 2a15.3 15.3 0 0 1 4 10 15.3 15.3 0 0 1-4 10 15.3 15.3 0 0 1-4-10 15.3 15.3 0 0 1 4-10z")
						span.btn-label {{ t.language }}
						span.filter-dot(v-if="selectedLanguages.length")
					.dropdown-menu(v-if="openDropdown === 'language'")
						label.dropdown-item(v-for="lang in availableLanguages", :key="lang")
							input(type="checkbox", :value="lang", v-model="selectedLanguages")
							| {{ formatLanguageLabel(lang) }}
			.filter-group(v-if="availableTracks.length > 1")
				.dropdown-wrapper
					button.filter-btn(@click="toggleDropdown('track')", :class="{'active': selectedTracks.length}")
						svg.filter-icon(viewBox="0 0 24 24", fill="none", stroke="currentColor", stroke-width="2")
							path(d="M9.568 3H5.25A2.25 2.25 0 0 0 3 5.25v4.318c0 .597.237 1.17.659 1.591l9.581 9.581c.699.699 1.78.872 2.607.33a18.095 18.095 0 0 0 5.223-5.223c.542-.827.369-1.908-.33-2.607L11.16 3.66A2.25 2.25 0 0 0 9.568 3Z")
							path(d="M6 6h.008v.008H6V6Z")
						span.btn-label {{ t.track }}
						span.filter-dot(v-if="selectedTracks.length")
					.dropdown-menu(v-if="openDropdown === 'track'")
						label.dropdown-item(v-for="track in availableTracks", :key="String(track.id)")
							input(type="checkbox", :value="String(track.id)", v-model="selectedTracks")
							span.track-color(v-if="track.color", :style="{'background-color': track.color}")
							| {{ getLocalizedString(track.name) }}
						.dropdown-actions(v-if="selectedTracks.length")
							button.clear-btn(@click="selectedTracks = []") {{ t.clear }}
			button.filter-btn.clear-filters-btn(
				v-if="hasActiveFilters",
				:title="t.reset_all_filters",
				:aria-label="t.reset_all_filters",
				@click="clearAllFilters"
			)
				svg.filter-icon(viewBox="0 0 24 24", fill="none", stroke="currentColor", stroke-width="2", stroke-linecap="round", stroke-linejoin="round")
					line(x1="4" y1="4" x2="20" y2="4")
					line(x1="7" y1="9" x2="17" y2="9")
					line(x1="10" y1="14" x2="14" y2="14")
					path(d="M17 17l4 4m0-4l-4 4")
		button.filter-btn.mobile-toggle-btn.mobile-more-toggle(
			@click="toggleMobileMore",
			:class="{'active': mobileMoreOpen}",
			:aria-expanded="mobileMoreOpen ? 'true' : 'false'",
			:aria-label="t.more")
			svg.filter-icon(viewBox="0 0 24 24", fill="none", stroke="currentColor", stroke-width="2")
				circle(cx="5" cy="12" r="1.5")
				circle(cx="12" cy="12" r="1.5")
				circle(cx="19" cy="12" r="1.5")
			span.btn-label {{ t.more }}
		.toolbar-secondary(:class="{'open': mobileMoreOpen}", ref="mobileMorePanel")
			.sort-group
				.dropdown-wrapper
					button.filter-btn(@click="toggleDropdown('sort')")
						svg.filter-icon(viewBox="0 0 24 24", fill="none", stroke="currentColor", stroke-width="2")
							path(d="M3 7.5 7.5 3m0 0L12 7.5M7.5 3v13.5m13.5 0L16.5 21m0 0L12 16.5m4.5 4.5V7.5")
						span.btn-label {{ currentSortLabel }}
					.dropdown-menu(v-if="openDropdown === 'sort'")
						button.dropdown-item(v-for="opt in sortOptions", :key="opt.value", :class="{'selected': sortBy === opt.value}", @click="setSort(opt.value)")
							| {{ opt.label }}
			.view-toggle(v-if="filteredSpeakers.length")
				button.filter-btn.view-btn(@click="toggleView", :title="activeViewMode === 'list' ? t.view_details : t.view_list")
					svg.filter-icon(v-if="activeViewMode === 'list'", viewBox="0 0 24 24", fill="none", stroke="currentColor", stroke-width="2")
						path(d="M4 6h16M4 12h16M4 18h16")
					svg.filter-icon(v-else, viewBox="0 0 24 24", fill="none", stroke="currentColor", stroke-width="2")
						rect(x="3" y="3" width="7" height="7")
						rect(x="14" y="3" width="7" height="7")
						rect(x="3" y="14" width="7" height="7")
						rect(x="14" y="14" width="7" height="7")
	.speakers-grid(v-if="filteredSpeakers.length && activeViewMode === 'list'")
		a.speaker-card(
			v-for="(speaker, idx) in filteredSpeakers",
			:key="speaker.code || idx",
			:href="getSpeakerLink(speaker)",
			@click="onSpeakerClick($event, speaker)"
		)
			.speaker-avatar
				img(
					v-if="speaker.avatar_thumbnail_tiny || speaker.avatar_thumbnail_default || speaker.avatar || speaker.avatar_url",
					:src="speaker.avatar_thumbnail_tiny || speaker.avatar_thumbnail_default || speaker.avatar || speaker.avatar_url",
					:alt="speaker.name",
					loading="lazy",
					decoding="async"
				)
				.avatar-placeholder(v-else)
					svg(viewBox="0 0 24 24")
						path(fill="currentColor", d="M12,1A5.8,5.8 0 0,1 17.8,6.8A5.8,5.8 0 0,1 12,12.6A5.8,5.8 0 0,1 6.2,6.8A5.8,5.8 0 0,1 12,1M12,15C18.63,15 24,17.67 24,21V23H0V21C0,17.67 5.37,15 12,15Z")
			.speaker-info
				.name {{ speaker.name || t.speaker_fallback }}
				p.speaker-role(v-if="speaker.speaker_role") {{ speaker.speaker_role }}
				p.speaker-attribution(v-if="(speaker.avatar_thumbnail_tiny || speaker.avatar_thumbnail_default || speaker.avatar || speaker.avatar_url) && (speaker.avatar_source || speaker.avatar_license)")
					span(v-if="speaker.avatar_source") {{ t.photo_source }}: {{ speaker.avatar_source }}
					span(v-if="speaker.avatar_source && speaker.avatar_license") {{ ' · ' }}
					span(v-if="speaker.avatar_license") {{ t.photo_license }}: {{ speaker.avatar_license }}
				.biography(v-if="speaker.biography")
					markdown-content(:markdown="speaker.biography")
				.sessions-list(v-if="speaker.sessions && speaker.sessions.length")
					span.session-title(v-for="(session, s_idx) in speaker.sessions", :key="session.slot_id || session.id || s_idx")
						| {{ getLocalizedString(session.title) }}
						span.separator(v-if="s_idx < speaker.sessions.length - 1") ,&nbsp;
	.speakers-details(v-else-if="filteredSpeakers.length && activeViewMode === 'details'")
		.featured-speakers-grid(ref="featuredSpeakersGrid", :style="featuredGridStyle")
			.featured-speaker-stack(v-for="(column, columnIndex) in featuredColumns", :key="columnIndex")
				.featured-speaker-column(v-for="speaker in column", :key="speaker.code")
					details.featured-speaker-card
						summary.featured-speaker-summary
							.thumbnail
								img(
									v-if="speaker.avatar_thumbnail_default || speaker.avatar || speaker.avatar_url || speaker.avatar_thumbnail_tiny",
									:src="speaker.avatar_thumbnail_default || speaker.avatar || speaker.avatar_url || speaker.avatar_thumbnail_tiny",
									:alt="speaker.name || t.speaker_fallback",
									loading="lazy",
									decoding="async"
								)
								.avatar-placeholder(v-else)
									svg(viewBox="0 0 24 24")
										path(fill="currentColor", d="M12,1A5.8,5.8 0 0,1 17.8,6.8A5.8,5.8 0 0,1 12,12.6A5.8,5.8 0 0,1 6.2,6.8A5.8,5.8 0 0,1 12,1M12,15C18.63,15 24,17.67 24,21V23H0V21C0,17.67 5.37,15 12,15Z")
								.caption.text-center
									h4.speaker-name-caption
										span.speaker-clamp {{ speaker.name || t.speaker_fallback }}
									p.speaker-role-caption
										span.speaker-clamp {{ speaker.speaker_role }}
									markdown-content.featured-speaker-preview-bio(v-if="speaker.biography", :markdown="speaker.biography")
									.featured-speaker-attribution(v-if="(speaker.avatar_thumbnail_default || speaker.avatar || speaker.avatar_url || speaker.avatar_thumbnail_tiny) && (speaker.avatar_source || speaker.avatar_license)")
										p.speaker-attribution-item(v-if="speaker.avatar_source") {{ t.photo_source }}: {{ speaker.avatar_source }}
										p.speaker-attribution-item(v-if="speaker.avatar_license") {{ t.photo_license }}: {{ speaker.avatar_license }}
							.featured-speaker-social-row
								speaker-social-links(:links="speaker.social_links", alignment="flex-start")
								a.featured-speaker-profile-link(:href="getSpeakerLink(speaker)", @click="onSpeakerClick($event, speaker)") {{ t.view_profile }}
						.featured-speaker-details(v-if="speaker.sessions && speaker.sessions.length")
							.featured-speaker-sessions
								h4 {{ t.sessions }}
								.featured-speaker-session(v-for="session in speaker.sessions", :key="session.slot_id || session.id")
									small.featured-speaker-session-time(v-if="!sessionIsPending(session)") {{ formatSessionDateTime(session) }}
									small.featured-speaker-session-room(v-if="sessionRoomName(session) && !sessionIsPending(session)") {{ sessionRoomName(session) }}
									a.featured-speaker-session-link(
										:class="{'featured-speaker-session-pending': sessionIsPending(session)}",
										:href="getSessionLink(session)",
										:style="getSessionStyle(session)",
										@click="onSessionClick($event, session)"
									)
										span.featured-speaker-session-slot {{ sessionIsPending(session) ? t.coming_soon : formatSessionSlot(session) }}
										span.featured-speaker-session-title {{ getLocalizedString(session.title) }}
								p.schedule-pending-note(v-if="hasPendingSession(speaker)") {{ t.tentative_session }}
	.empty(v-if="loadError")
		| {{ t.load_error }}
	.empty(v-else-if="!isLoadingMore && !filteredSpeakers.length")
		| {{ t.no_speakers_found }}
	list-pagination(
		v-if="showPagination",
		:current-page="currentPage",
		:total-pages="resolvedTotalPages",
		:items="visiblePages",
		:status="pageStatusLabel",
		:aria-label="t.pagination",
		:previous-label="t.previous",
		:previous-aria-label="t.previous_page",
		:next-label="t.next",
		:next-aria-label="t.next_page",
		:item-aria-label="pageButtonLabel",
		:loading="isLoadingMore",
		@change="goToPage"
	)
	.view-all-speakers(v-if="showViewAllSpeakers")
		a.view-all-speakers-link(:href="speakersPageUrl") {{ t.view_all_speakers }}
	.loading(v-if="isLoadingMore", :class="{'is-initial': !filteredSpeakers.length}", role="status", :aria-label="t.loading")
		bunt-progress-circular(:size="filteredSpeakers.length ? 'big' : 'huge'", :page="true")
	.backdrop(v-if="openDropdown || mobileFiltersOpen || mobileMoreOpen", @click="closeToolbarOverlays")
</template>

<script>
import moment from 'moment-timezone'
import { getLocalizedString, compareFeaturedSpeakers, isFeaturedSpeakersSortAvailable, isTalkSchedulePending, sessionsForSpeaker, tentativeSessionText, visiblePageItems, pageStatusRange } from '../utils'
import ListPagination from './ListPagination.vue'
import MarkdownContent from './MarkdownContent'
import SpeakerSocialLinks from './SpeakerSocialLinks.vue'
import { logOperational } from '../operationalLog.js'
import { getLanguageNativeLabel } from '../../../i18n/index.js'

function normalizeLocaleCode (code) {
	if (!code || typeof code !== 'string') return null
	return code.replace(/_/g, '-').trim().toLowerCase()
}

function localePrimary (code) {
	const normalized = normalizeLocaleCode(code)
	if (!normalized) return null
	return normalized.split('-')[0] || null
}

export default {
	name: 'SpeakersList',
	components: { MarkdownContent, SpeakerSocialLinks, ListPagination },
	inject: {
		scheduleData: { default: null },
		eventUrl: { default: '' },
		generateSpeakerLinkUrl: {
			default() {
				return ({speaker}) => `#speakers/${speaker.code}`
			}
		},
		onSessionLinkClick: {
			default() {
				return () => {}
			}
		},
		onSpeakerLinkClick: {
			default() {
				return () => {}
			}
		},
		translationMessages: { default: () => ({}) }
	},
	props: {
		speakers: {
			type: Array,
			default: () => []
		},
		hideToolbar: {
			type: Boolean,
			default: false
		},
		featuredOnly: {
			type: Boolean,
			default: false
		},
		viewMode: {
			type: String,
			default: 'details',
			validator: (value) => ['list', 'details'].includes(value)
		}
	},
	data() {
		return {
			getLocalizedString,
			searchQuery: '',
			speakersFromApi: [],
			nextPageUrl: null,
			totalCount: 0,
			currentPage: 1,
			totalPages: 0,
			pageSize: 48,
			isLoadingMore: false,
			loadError: false,
			searchTimeout: null,
			sortBy: 'featured',
			openDropdown: null,
			activeViewMode: this.viewMode,
			mobileFiltersOpen: false,
			speakersGridWidth: 0,
			featuredCardWidth: 360,
			mobileMoreOpen: false,
			selectedLanguages: [],
			selectedTracks: [],
			metaData: null,
			filtersReady: false,
		}
	},
	mounted() {
		document.addEventListener('click', this.onOutsideClick, true)
		if (!this.featuredOnly) {
			const urlParams = new URLSearchParams(window.location.search)
			if (urlParams.has('q')) {
				this.searchQuery = urlParams.get('q')
			}
			if (urlParams.has('language')) {
				this.selectedLanguages = urlParams.getAll('language')
			}
			if (urlParams.has('track')) {
				this.selectedTracks = urlParams.getAll('track').map(String)
			}
			const pageParam = Number(urlParams.get('page'))
			if (Number.isInteger(pageParam) && pageParam > 0) {
				this.currentPage = pageParam
			}
		}
		const metaEl = document.getElementById('pretalx-speakers-meta')
		if (metaEl) {
			try { this.metaData = JSON.parse(metaEl.textContent) } catch (e) { /* ignore */ }
		}
		
		if (!this.featuredOnly && !this.featuredSortAvailable && this.sortBy === 'featured') {
			this.sortBy = 'a-z'
		}
		if (!this.usesLocalSpeakers) {
			this.fetchSpeakers({page: this.currentPage})
		}
		this.filtersReady = true
		this.syncFeaturedCardWidth()
		this.featuredCardMedia = window.matchMedia('(min-width: 768px)')
		this.featuredCardMedia.addEventListener('change', this.syncFeaturedCardWidth)
		this.observeFeaturedSpeakersGrid()
	},
	watch: {
		featuredSortAvailable(available) {
			if (!this.featuredOnly && !available && this.sortBy === 'featured') {
				this.sortBy = 'a-z'
			}
		},
		searchQuery() {
			if (!this.filtersReady || this.usesLocalSpeakers) return
			if (this.searchTimeout) clearTimeout(this.searchTimeout)
			this.searchTimeout = setTimeout(() => {
				this.updateUrlAndFetch({page: 1})
			}, 300)
		},
		selectedLanguages() {
			if (!this.filtersReady || this.usesLocalSpeakers) return
			this.updateUrlAndFetch({page: 1})
		},
		selectedTracks() {
			if (!this.filtersReady || this.usesLocalSpeakers) return
			this.updateUrlAndFetch({page: 1})
		},
		filteredSpeakers() {
			if (this.activeViewMode === 'details') this.observeFeaturedSpeakersGrid()
		}
	},
	beforeUnmount() {
		document.removeEventListener('click', this.onOutsideClick, true)
		if (this.searchTimeout) clearTimeout(this.searchTimeout)
		this.featuredCardMedia?.removeEventListener('change', this.syncFeaturedCardWidth)
		this.featuredSpeakersGridObserver?.disconnect()
	},
	computed: {
		speakerCodeFromAny() {
			return (sp) => {
				if (!sp) return null
				if (typeof sp === 'string') return sp
				return sp.code || null
			}
		},
		t() {
			const m = this.translationMessages || {}
			return {
				speaker_fallback: m.speaker_fallback || this.$t('Speaker'),
				photo_source: m.photo_source || this.$t('Photo source'),
				photo_license: m.photo_license || this.$t('Photo license'),
				no_speakers_found: m.no_speakers_found || this.$t('No speakers found.'),
				load_error: m.load_error || this.$t('Could not load speakers. Please try again.'),
				search_speakers: m.search_speakers || this.$t('Search speakers…'),
				language: m.language || this.$t('Language'),
				track: m.track || this.$t('Track'),
				sort: m.sort || this.$t('Sort'),
				a_to_z: m.a_to_z || this.$t('A → Z'),
				z_to_a: m.z_to_a || this.$t('Z → A'),
				featured: m.featured || this.$t('Featured'),
				sessions: m.sessions || this.$t('Sessions'),
				coming_soon: m.schedule_pending_secondary || this.$t('To be announced'),
				tentative_session: tentativeSessionText(m),
				view_profile: m.view_profile || this.$t('View speaker profile'),
				view_list: m.view_list || this.$t('Switch to list view'),
				view_details: m.view_details || this.$t('Switch to details view'),
				clear: m.clear || this.$t('Clear'),
				reset_all_filters: m.reset_all_filters || this.$t('Reset all filters'),
				filters: m.filters || this.$t('Filters'),
				more: m.more || this.$t('More'),
				loading: m.loading || this.$t('Loading…'),
				pagination: m.pagination || this.$t('Speakers pagination'),
				previous: m.previous || this.$t('Prev'),
				next: m.next || this.$t('Next'),
				previous_page: m.previous_page || this.$t('Previous page'),
				next_page: m.next_page || this.$t('Next page'),
				more_pages: m.more_pages || this.$t('More pages'),
				featured_speakers: m.featured_speakers || this.$t('Featured Speakers'),
				view_all_speakers: m.view_all_speakers || this.$t('View all speakers'),
			}
		},
		showViewAllSpeakers() {
			return this.featuredOnly && this.scheduleData?.schedule?.speakers_list_public === true
		},
		speakersPageUrl() {
			const base = String(this.eventUrl || '').replace(/\/?$/, '/')
			return `${base}speakers/`
		},
		usesLocalSpeakers() {
			if (this.featuredOnly) return true
			if (this.speakers?.length) return true
			// Video always injects scheduleLoaded as a boolean. Agenda omits it so pagination can run.
			if (this.scheduleData?.scheduleLoaded !== undefined) return true
			if (this.scheduleData?.schedule?.speakers?.length) return true
			return Boolean((this.scheduleData?.schedule?.talks || []).length)
		},
		resolvedTotalCount() {
			if (this.featuredOnly && this.usesLocalSpeakers) return this.unpaginatedSpeakers.length
			return this.totalCount
		},
		resolvedTotalPages() {
			if (this.featuredOnly && this.usesLocalSpeakers) {
				return Math.max(1, Math.ceil(this.resolvedTotalCount / this.pageSize) || 1)
			}
			return this.totalPages
		},
		showPagination() {
			if (this.featuredOnly) return this.resolvedTotalPages > 1
			return !this.usesLocalSpeakers && this.resolvedTotalPages > 1
		},
		featuredColumnCapacity() {
			const available = this.speakersGridWidth || (window.innerWidth >= 768 ? Math.min(window.innerWidth - 32, 1140) : 400)
			if (available >= 960) return 4
			if (available >= 720) return 3
			if (available >= 480) return 2
			return 1
		},
		featuredGridStyle() {
			return {'--speaker-columns': this.featuredColumnCapacity}
		},
		featuredColumns() {
			const speakers = this.filteredSpeakers
			const count = this.featuredColumnCapacity
			const columnCount = Math.min(count, Math.max(speakers.length, 1))
			const columns = Array.from({length: columnCount}, () => [])
			speakers.forEach((speaker, index) => {
				columns[index % columnCount].push(speaker)
			})
			return columns
		},
		pageStatusLabel() {
			if (!this.resolvedTotalCount || this.resolvedTotalPages <= 1) return ''
			if (this.usesLocalSpeakers && !this.featuredOnly) return ''
			const range = pageStatusRange(this.currentPage, this.pageSize, this.resolvedTotalCount)
			if (!range) return ''
			const label = this.featuredOnly
				? 'Showing {{start}}–{{end}} of {{total}} featured speakers'
				: 'Showing {{start}}–{{end}} of {{total}} speakers'
			return this.$t(label, range)
		},
		visiblePages() {
			return visiblePageItems(this.resolvedTotalPages, this.currentPage)
		},
		availableLanguages() {
			if (this.metaData?.content_locales?.length) {
				return this.metaData.content_locales
			}
			const locales = (this.scheduleData?.schedule?.content_locales || []).filter(Boolean)
			if (locales.length) return [...new Set(locales)].sort()
			const langs = new Set()
			for (const talk of this.rawTalks) {
				if (talk.content_locale) langs.add(talk.content_locale)
			}
			return [...langs].sort()
		},
		availableTracks() {
			if (this.metaData?.tracks?.length) {
				return this.metaData.tracks
			}
			return this.scheduleData?.schedule?.tracks || []
		},
		rawTalks() {
			return this.scheduleData?.schedule?.talks || []
		},
		resolvedSessions() {
			return this.scheduleData?.sessions || []
		},
		hasActiveFilters() {
			return Boolean(this.searchQuery) || this.selectedLanguages.length > 0 || this.selectedTracks.length > 0
		},
		featuredSortAvailable() {
			if (this.usesLocalSpeakers) {
				return isFeaturedSpeakersSortAvailable({
					flags: this.scheduleData?.schedule?.feature_flags || {},
					speakers: this.speakers?.length ? this.speakers : (this.scheduleData?.schedule?.speakers || []),
				})
			}
			return isFeaturedSpeakersSortAvailable({
				flags: this.metaData?.feature_flags || {},
				speakers: this.metaData?.has_featured_speakers ? [{ is_featured: true }] : [],
			})
		},
		sortOptions() {
			const options = [
				{ value: 'a-z', label: this.t.a_to_z },
				{ value: 'z-a', label: this.t.z_to_a },
			]
			if (this.featuredSortAvailable) {
				options.unshift({ value: 'featured', label: this.t.featured })
			}
			return options
		},
		currentSortLabel() {
			const opt = this.sortOptions.find(o => o.value === this.sortBy)
			return opt ? opt.label : this.t.a_to_z
		},
		resolvedSpeakers() {
			if (this.speakers?.length) return this.speakers
			if (!this.scheduleData) return []
			const schedule = this.scheduleData.schedule
			let sessionsBySpeaker = this.scheduleData.sessionsBySpeaker || {}
			if (!Object.keys(sessionsBySpeaker).length) {
				const talks = this.resolvedSessions.length ? this.resolvedSessions : this.rawTalks
				sessionsBySpeaker = talks
					.flatMap((talk) => (talk.speakers || []).map((sp) => [this.speakerCodeFromAny(sp), talk]))
					.reduce((acc, [code, talk]) => {
						if (!code) return acc
						if (!acc[code]) acc[code] = []
						acc[code].push(talk)
						return acc
					}, {})
			}
			return (schedule?.speakers || []).map(speaker => ({
				...speaker,
				sessions: sessionsForSpeaker(sessionsBySpeaker, speaker.code),
			}))
		},
		trackFilteredSpeakers() {
			if (!this.selectedTracks.length) return this.resolvedSpeakers
			const trackSet = new Set(this.selectedTracks.map(String))
			return this.resolvedSpeakers.filter(speaker => {
				for (const s of (speaker.sessions || [])) {
					if (trackSet.has(String(s?.track?.id ?? s?.track))) return true
				}
				return false
			})
		},
		languageFilteredSpeakers() {
			if (!this.selectedLanguages.length) return this.trackFilteredSpeakers
			const fallbackLocale = this.scheduleData?.schedule?.content_locales?.[0] || null
			const selectedExact = new Set(this.selectedLanguages.map(normalizeLocaleCode).filter(Boolean))
			const selectedPrimary = new Set(
				this.selectedLanguages
					.map(localePrimary)
					.filter(Boolean)
			)
			return this.trackFilteredSpeakers.filter(speaker => {
				for (const s of (speaker.sessions || [])) {
					const sessionLocale = s?.content_locale || fallbackLocale
					if (!sessionLocale) continue
					const normalized = normalizeLocaleCode(sessionLocale)
					if (!normalized) continue
					if (selectedExact.has(normalized)) return true
					const primary = localePrimary(normalized)
					if (primary && selectedPrimary.has(primary)) return true
				}
				return false
			})
		},
		sortedSpeakers() {
			const speakers = [...this.languageFilteredSpeakers]
			const byName = (a, b, dir = 1) => {
				const an = (a.name || '').trim()
				const bn = (b.name || '').trim()
				if (!!an !== !!bn) return an ? -1 : 1
				return dir * an.localeCompare(bn)
			}
			if (this.sortBy === 'featured') {
				return speakers.sort((a, b) => compareFeaturedSpeakers(a, b, { featuredFirst: true }))
			}
			if (this.sortBy === 'a-z') {
				return speakers.sort((a, b) => byName(a, b))
			}
			if (this.sortBy === 'z-a') {
				return speakers.sort((a, b) => byName(a, b, -1))
			}
			return speakers.sort((a, b) => byName(a, b))
		},
		unpaginatedSpeakers() {
			if (this.usesLocalSpeakers) {
				let speakers = this.sortedSpeakers
				if (this.featuredOnly) {
					speakers = speakers.filter(speaker => speaker.is_featured)
				}
				if (!this.searchQuery) return speakers
				const q = this.searchQuery.toLowerCase()
				return speakers.filter(speaker => {
					const name = (speaker.name || '').toLowerCase()
					const bio = (speaker.biography || '').toLowerCase()
					const sessionTitles = (speaker.sessions || [])
						.map(s => (getLocalizedString(s.title) || '').toLowerCase())
						.join(' ')
					return [name, bio, sessionTitles].some(f => f.includes(q))
				})
			}
			return this.speakersFromApi
		},
		filteredSpeakers() {
			const speakers = this.unpaginatedSpeakers
			if (!(this.featuredOnly && this.usesLocalSpeakers)) return speakers
			const start = (this.currentPage - 1) * this.pageSize
			return speakers.slice(start, start + this.pageSize)
		}
	},
	methods: {
		onOutsideClick(event) {
			const path = typeof event.composedPath === 'function'
				? event.composedPath()
				: (() => {
					const nodes = []
					let node = event.target || null
					while (node) {
						nodes.push(node)
						node = node.parentNode
					}
					return nodes
				})()

			if (this.$refs.featuredSpeakersGrid) {
				const openDetails = this.$refs.featuredSpeakersGrid.querySelectorAll('details.featured-speaker-card[open]')
				openDetails.forEach(details => {
					if (!path.includes(details)) {
						details.removeAttribute('open')
					}
				})
			}

			if (path.includes(this.$el)) return
			this.closeToolbarOverlays()
		},
		updateUrlAndFetch({page} = {}) {
			if (this.usesLocalSpeakers) return
			if (page) this.currentPage = page
			else this.currentPage = 1
			this.syncListUrl()
			this.fetchSpeakers({page: this.currentPage})
		},
		syncListUrl() {
			if (this.featuredOnly) return
			const url = new URL(window.location.href)
			if (this.searchQuery) url.searchParams.set('q', this.searchQuery)
			else url.searchParams.delete('q')

			url.searchParams.delete('language')
			this.selectedLanguages.forEach(lang => url.searchParams.append('language', lang))

			url.searchParams.delete('track')
			this.selectedTracks.forEach(track => url.searchParams.append('track', track))

			if (this.currentPage > 1) url.searchParams.set('page', String(this.currentPage))
			else url.searchParams.delete('page')

			window.history.replaceState({}, '', url)
		},
		pageButtonLabel(item) {
			if (item === 'ellipsis') return this.t.more_pages
			return this.$t('Page {{page}}', {page: item})
		},
		formatLanguageLabel(code) {
			if (!code) return ''
			return getLanguageNativeLabel(code) || code
		},
		clearAllFilters() {
			this.searchQuery = ''
			this.selectedLanguages = []
			this.selectedTracks = []
			this.sortBy = this.featuredSortAvailable ? 'featured' : 'a-z'
			this.openDropdown = null
			if (!this.usesLocalSpeakers) this.updateUrlAndFetch({page: 1})
		},
		toggleDropdown(name) {
			this.openDropdown = this.openDropdown === name ? null : name
		},
		goToPage(page) {
			if (!Number.isInteger(page) || page < 1 || page > this.resolvedTotalPages || page === this.currentPage) return
			if (this.usesLocalSpeakers) {
				this.currentPage = page
				this.$el?.scrollTo?.({top: 0})
				return
			}
			this.updateUrlAndFetch({page})
			this.$el?.scrollTo?.({top: 0})
		},
		closeToolbarOverlays() {
			this.openDropdown = null
			this.mobileFiltersOpen = false
			this.mobileMoreOpen = false
		},
		toggleMobileFilters() {
			this.mobileFiltersOpen = !this.mobileFiltersOpen
			if (this.mobileFiltersOpen) {
				this.mobileMoreOpen = false
				this.openDropdown = null
			}
		},
		toggleMobileMore() {
			this.mobileMoreOpen = !this.mobileMoreOpen
			if (this.mobileMoreOpen) {
				this.mobileFiltersOpen = false
				this.openDropdown = null
			}
		},
		getSpeakerLink(speaker) {
			return this.generateSpeakerLinkUrl({speaker})
		},
		onSpeakerClick(event, speaker) {
			this.onSpeakerLinkClick(event, speaker)
		},
		sessionIsPending(session) {
			return isTalkSchedulePending(session)
		},
		hasPendingSession(speaker) {
			return (speaker?.sessions || []).some((session) => this.sessionIsPending(session))
		},
		getSessionLink(session) {
			const code = session?.code || session?.id
			const base = (this.eventUrl || '').replace(/\/?$/, '/')
			return code ? `${base}talk/${code}/` : undefined
		},
		onSessionClick(event, session) {
			this.onSessionLinkClick(event, session)
		},
		async fetchSpeakers({page} = {}) {
			if (this.usesLocalSpeakers) return
			this.isLoadingMore = true
			this.loadError = false

			if (this.fetchController) {
				this.fetchController.abort()
			}
			this.fetchController = new AbortController()

			try {
				const requestedPage = page || this.currentPage || 1
				const base = (this.eventUrl || '').replace(/\/?$/, '/')
				const baseApi = base ? `${base}speakers/` : window.location.href
				const baseUrl = new URL(baseApi, window.location.origin)
				baseUrl.searchParams.set('format', 'json')
				if (this.searchQuery) baseUrl.searchParams.set('q', this.searchQuery)

				baseUrl.searchParams.delete('language')
				this.selectedLanguages.forEach(lang => baseUrl.searchParams.append('language', lang))

				baseUrl.searchParams.delete('track')
				this.selectedTracks.forEach(track => baseUrl.searchParams.append('track', track))

				if (!this.featuredOnly && this.sortBy && this.sortBy !== 'featured') {
					baseUrl.searchParams.set('sort', this.sortBy)
				}
				if (this.featuredOnly) baseUrl.searchParams.set('featured', '1')
				if (requestedPage > 1) baseUrl.searchParams.set('page', String(requestedPage))
				const res = await fetch(baseUrl.toString(), { signal: this.fetchController.signal })
				if (!res.ok) throw new Error(`HTTP error! status: ${res.status}`)
				const data = await res.json()
				this.speakersFromApi = data.results || []
				if (typeof data.count === 'number') this.totalCount = data.count
				this.currentPage = typeof data.page === 'number' ? data.page : requestedPage
				if (typeof data.page_size === 'number' && data.page_size > 0) this.pageSize = data.page_size
				if (typeof data.num_pages === 'number') this.totalPages = data.num_pages
				else this.totalPages = this.totalCount && this.pageSize
					? Math.max(1, Math.ceil(this.totalCount / this.pageSize))
					: 1
				this.nextPageUrl = data.next || null
			} catch (e) {
				if (e.name !== 'AbortError') {
					logOperational({action: 'schedule.fetch', outcome: 'failure', backend: 'schedule_api', error_code: 'speakers_failed'})
					this.loadError = true
				}
			} finally {
				this.isLoadingMore = false
			}
		},
		getSessionStyle(session) {
			return {
				'--session-color': session?.track?.color || 'var(--pretalx-clr-primary)'
			}
		},
		sessionTimezone() {
			return this.scheduleData?.timezone || this.metaData?.timezone || ''
		},
		sessionHasAmPm() {
			if (this.scheduleData?.hasAmPm != null) return this.scheduleData.hasAmPm
			return Boolean(this.metaData?.has_ampm)
		},
		sessionRoomName(session) {
			const room = session?.room
			if (!room) return ''
			if (typeof room === 'string') return room
			return this.getLocalizedString(room.name || '')
		},
		formatSessionSlot(session) {
			const tz = this.sessionTimezone()
			const hasAmPm = this.sessionHasAmPm()
			if (!tz || !session?.start || !session?.end) return ''
			const start = moment.isMoment(session.start) ? session.start : moment.tz(session.start, tz)
			const end = moment.isMoment(session.end) ? session.end : moment.tz(session.end, tz)
			const fmt = hasAmPm ? 'h:mm A' : 'HH:mm'
			return `${start.clone().tz(tz).format(fmt)} - ${end.clone().tz(tz).format(fmt)}`
		},
		formatSessionDateTime(session) {
			const tz = this.sessionTimezone()
			const hasAmPm = this.sessionHasAmPm()
			if (!tz || !session?.start) return ''
			const start = moment.isMoment(session.start) ? session.start : moment.tz(session.start, tz)
			const fmt = hasAmPm ? 'MMM D, YYYY h:mm A' : 'MMM D, YYYY HH:mm'
			return start.clone().tz(tz).format(fmt)
		},
		setSort(value) {
			this.sortBy = value
			this.openDropdown = null
			if (!this.usesLocalSpeakers) this.updateUrlAndFetch({page: 1})
		},

		toggleView() {
			this.activeViewMode = this.activeViewMode === 'list' ? 'details' : 'list'
			this.observeFeaturedSpeakersGrid()
		},
		syncFeaturedCardWidth() {
			this.featuredCardWidth = window.matchMedia('(min-width: 768px)').matches ? 360 : 400
		},
		observeFeaturedSpeakersGrid() {
			this.$nextTick(() => {
				const grid = this.$refs.featuredSpeakersGrid
				if (!grid) return
				if (!this.featuredSpeakersGridObserver) {
					this.featuredSpeakersGridObserver = new ResizeObserver((entries) => {
						const width = Math.round(entries[0]?.contentRect?.width || 0)
						if (width > 0 && width !== this.speakersGridWidth) this.speakersGridWidth = width
					})
				}
				this.featuredSpeakersGridObserver.disconnect()
				this.featuredSpeakersGridObserver.observe(grid)
				const width = Math.round(grid.getBoundingClientRect().width)
				if (width > 0) this.speakersGridWidth = width
			})
		}
	}
}
</script>

<style lang="stylus">
.c-speakers-list
	display: flex
	flex-direction: column
	min-height: 0
	min-width: 0
	width: 100%
	max-width: 100%
	position: relative
	&.is-embedded
		overflow: visible !important
		height: auto
		min-height: 0
	h3#featured-speakers-heading
		margin-top: 0
		font-family: inherit
		font-size: 24px
		font-weight: 500
		line-height: 1.1
		color: inherit
	.speakers-toolbar
		display: flex
		align-items: center
		gap: 8px
		padding: 6px 0 0
		flex-wrap: wrap
		min-width: 0
		width: 100%
		max-width: 100%
		box-sizing: border-box
		position: relative
		.toolbar-filters,
		.toolbar-secondary
			display: flex
			align-items: center
			gap: 8px
			flex-wrap: wrap
		.search-box
			display: flex
			align-items: center
			gap: 8px
			border: 1px solid #ddd
			border-radius: 6px
			padding: 0 10px
			min-height: 36px
			box-sizing: border-box
			background: #fff
			flex: 1 1 260px
			min-width: 220px
			max-width: 100%
			&:focus-within
				border-color: var(--pretalx-clr-primary, #3aa57c)
				box-shadow: 0 0 0 2px rgba(58, 165, 124, 0.15)
			.search-icon
				width: 16px
				height: 16px
				flex-shrink: 0
				color: #999
			.search-input
				flex: 1
				min-width: 0
				border: none
				outline: none
				font-size: 14px
				background: transparent
				&::placeholder
					color: #999
			.search-clear
				border: none
				background: transparent
				cursor: pointer
				padding: 2px
				display: flex
				align-items: center
				color: #999
				&:hover
					color: #333
				svg
					width: 14px
					height: 14px
		.filter-group, .sort-group, .view-toggle
			flex: 0 1 auto
			min-width: 0
			position: relative
			.dropdown-wrapper
				position: relative
				max-width: 100%
		.filter-btn
			display: flex
			align-items: center
			justify-content: center
			gap: 5px
			padding: 0 12px
			min-height: 36px
			box-sizing: border-box
			border: 1px solid #ddd
			border-radius: 6px
			background: #fff
			font-size: 13px
			cursor: pointer
			white-space: nowrap
			min-width: 0
			max-width: 100%
			overflow: hidden
			text-overflow: ellipsis
			color: #555
			.btn-label
				flex: 1
				min-width: 0
				overflow: hidden
				text-overflow: ellipsis
			&:hover
				border-color: #bbb
				background: #f8f8f8
			&.active
				border-color: var(--pretalx-clr-primary, #3aa57c)
				color: var(--pretalx-clr-primary, #3aa57c)
				background: rgba(58, 165, 124, 0.06)
			.filter-icon
				width: 14px
				height: 14px
				flex-shrink: 0
			.filter-dot
				display: inline-block
				width: 7px
				height: 7px
				border-radius: 50%
				background: var(--pretalx-clr-primary, #3aa57c)
				flex-shrink: 0
				margin-left: 6px
			.mobile-toggle-badge
				display: inline-block
				width: 7px
				height: 7px
				border-radius: 50%
				background: var(--pretalx-clr-primary, #3aa57c)
				flex-shrink: 0
				margin-left: 6px
			&.clear-filters-btn
				padding: 0 10px
				justify-content: center
			&.mobile-toggle-btn
				display: none
				padding: 0 10px
				font-weight: 600
			&.view-btn
				padding: 0 10px
				flex: 0 0 auto
		.dropdown-menu
			position: absolute
			top: calc(100% + 4px)
			left: 0
			background: #fff
			border: 1px solid #ddd
			border-radius: 6px
			box-shadow: 0 4px 12px rgba(0, 0, 0, 0.12)
			z-index: 100
			min-width: 180px
			max-width: 360px
			box-sizing: border-box
			max-height: 260px
			overflow-y: auto
			overflow-x: hidden
			padding: 4px 0
			.dropdown-item
				display: flex
				align-items: center
				gap: 6px
				padding: 7px 12px
				font-size: 13px
				cursor: pointer
				border: none
				background: none
				width: auto
				text-align: left
				min-width: 0
				white-space: normal
				overflow-wrap: anywhere
				color: #333
				&:hover
					background: #f5f5f5
				&.selected
					color: var(--pretalx-clr-primary, #3aa57c)
					font-weight: 600
				input[type="checkbox"]
					accent-color: var(--pretalx-clr-primary, #3aa57c)
				.track-color
					display: inline-block
					width: 10px
					height: 10px
					border-radius: 2px
					flex-shrink: 0
			@media (max-width: 420px)
				max-width: 90vw
		.sort-group
			.dropdown-menu
				left: auto
				right: 0
				width: max-content
				min-width: unset
			.dropdown-actions
				border-top: 1px solid #eee
				padding: 4px 8px
				.clear-btn
					border: none
					background: none
					color: var(--pretalx-clr-primary, #3aa57c)
					font-size: 12px
					cursor: pointer
					padding: 4px
					&:hover
						text-decoration: underline
	.backdrop
		position: fixed
		top: 0
		left: 0
		right: 0
		bottom: 0
		z-index: 50
	.speakers-grid
		display: flex
		flex-direction: column
		padding: 10px 0
		gap: 12px
	.speakers-details
		display: flex
		flex-direction: column
		padding: 16px 0
		gap: 12px
		min-width: 0
		width: 100%
		max-width: 100%
		box-sizing: border-box

		.featured-speakers-grid
			display: flex
			justify-content: flex-start
			align-items: flex-start
			gap: 18px
			width: 100%
			min-width: 0
			max-width: 100%
			box-sizing: border-box

		.featured-speaker-stack
			flex: 1 1 0
			min-width: 0
			max-width: 400px
			display: flex
			flex-direction: column
			gap: 18px

		.featured-speaker-column
			min-width: 0
			display: flex

		.featured-speaker-card
			margin: 0
			width: 100%
			box-sizing: border-box
			display: flex
			flex-direction: column
			border-radius: 6px
			overflow: hidden
			background: $clr-white
			border: 1px solid $clr-grey-300

		.featured-speaker-summary
			cursor: pointer
			list-style: none
			&::-webkit-details-marker
				display: none

			.thumbnail
				margin: 0
				padding: 0
				border: none
				background: transparent
				img
					width: 100%
					aspect-ratio: 1 / 1
					object-fit: cover
					border-radius: 6px
					display: block
				.caption
					padding: 10px 6px 12px
					h4.speaker-name-caption
						margin: 8px 0 0
						color: $clr-primary-text-light
						font-size: 20px
						font-weight: 500
						line-height: 1.3
						height: calc(20px * 1.3)
						min-height: calc(20px * 1.3)
						overflow: hidden
					.speaker-role-caption
						margin: 3px 0 0
						color: $clr-secondary-text-light
						font-size: 14px
						line-height: 1.3
						height: calc(14px * 1.3)
						min-height: calc(14px * 1.3)
						overflow: hidden
					.speaker-clamp
						display: block
						white-space: nowrap
						overflow: hidden
						text-overflow: ellipsis
					.featured-speaker-preview-bio
						margin: 4px 0 0
						color: $clr-secondary-text-light
						font-size: 14px
						line-height: 1.4
						display: none
						overflow-wrap: anywhere
						text-overflow: ellipsis
						&.c-markdown-content
							font-size: inherit
							line-height: inherit
							color: inherit
							p, ul, ol, table, pre
								margin-top: 0.25em
								margin-bottom: 0.25em
								&:first-child
									margin-top: 0
								&:last-child
									margin-bottom: 0

		.featured-speaker-summary:hover .thumbnail .caption,
		.featured-speaker-summary:focus-within .thumbnail .caption,
		.featured-speaker-card[open] .featured-speaker-summary .thumbnail .caption
			h4.speaker-name-caption,
			.speaker-role-caption
				height: auto
				overflow: visible
				background: $clr-white
			.speaker-clamp
				white-space: normal
				overflow: visible
				text-overflow: clip
				overflow-wrap: anywhere

		.featured-speaker-card[open] .featured-speaker-summary .thumbnail .caption .featured-speaker-preview-bio
			display: block
			overflow: visible

		.featured-speaker-attribution
			display: none
			margin: 6px 0 0
			font-size: 11px
			line-height: 1.35
			color: $clr-secondary-text-light
			overflow-wrap: anywhere
			.speaker-attribution-item
				margin: 2px 0 0
				&:first-child
					margin-top: 0

		.featured-speaker-card[open] .featured-speaker-summary .thumbnail .caption .featured-speaker-attribution
			display: block
			white-space: normal
			text-overflow: clip
			&.c-markdown-content
				display: block

		.avatar-placeholder
			width: 100%
			aspect-ratio: 1 / 1
			display: flex
			align-items: center
			justify-content: center
			background: $clr-grey-100
			color: $clr-grey-500
			svg
				width: 45%
				height: 45%

		.featured-speaker-details
			margin-top: 8px
			padding: 12px
			background: $clr-grey-100
			border-top: 1px solid $clr-grey-300

		.featured-speaker-divider
			margin: 12px 0 8px
			border-color: $clr-grey-300

		.featured-speaker-sessions
			margin-top: 0
			padding: 0
			h4
				margin: 0 0 10px
				color: $clr-primary-text-light
				font-size: 16px
				font-weight: 600

		.featured-speaker-session
			margin-bottom: 12px
			&:last-child
				margin-bottom: 0

		.featured-speaker-session-time
			display: block
			color: $clr-secondary-text-light
			margin-bottom: 4px
			font-size: 13px
			line-height: 1.35
			font-weight: 600
		.featured-speaker-session-room
			display: block
			color: $clr-secondary-text-light
			margin-bottom: 4px
			font-size: 12px
			line-height: 1.35

		.featured-speaker-session-link
			display: block
			background-color: var(--session-color, var(--pretalx-clr-primary))
			color: $clr-white
			border-radius: 4px
			padding: 9px 11px
			text-decoration: none
			cursor: pointer
			&:hover
				opacity: 0.92
				text-decoration: none

		.schedule-pending-note
			margin: 8px 0 0
			font-size: 12px
			font-weight: 400
			line-height: 1.35
			color: $clr-secondary-text-light
		.featured-speaker-session-pending
			cursor: pointer

		.featured-speaker-session-slot
			display: block
			font-size: 12px
			line-height: 1.2
			margin-bottom: 2px
			opacity: 0.92

		.featured-speaker-session-title
			display: block
			font-size: 14px
			font-weight: 600
			line-height: 1.3

		.featured-speaker-social-row
			display: none
			align-items: center
			gap: 1rem
			flex-wrap: wrap
			padding: 10px 12px

		.featured-speaker-card[open] .featured-speaker-social-row
			display: flex

		.featured-speaker-profile-link
			margin-left: auto
			color: var(--pretalx-clr-primary, var(--clr-primary))
			text-decoration: none
			white-space: nowrap
			font-size: 14px
			cursor: pointer
			&:hover
				text-decoration: underline
	&:not(.is-embedded)
		.speakers-details .featured-speaker-stack
			max-width: calc((100% - (18px * (var(--speaker-columns, 4) - 1))) / var(--speaker-columns, 4))
	.speaker-card
		display: flex
		align-items: flex-start
		gap: 12px
		padding: 12px
		border: 1px solid $clr-grey-300
		border-radius: 6px
		text-decoration: none
		color: $clr-primary-text-light
		cursor: pointer
		&:hover
			background-color: $clr-grey-100
			.name
				color: var(--pretalx-clr-primary, var(--clr-primary))
				text-decoration: underline
	.speaker-avatar
		flex-shrink: 0
		width: 64px
		height: 64px
		img, .avatar-placeholder
			width: 64px
			height: 64px
			border-radius: 50%
			object-fit: cover
			box-shadow: rgba(0, 0, 0, 0.12) 0px 1px 3px 0px, rgba(0, 0, 0, 0.24) 0px 1px 2px 0px
		.avatar-placeholder
			background: rgba(0,0,0,0.1)
			display: flex
			align-items: center
			justify-content: center
			svg
				width: 60%
				height: 60%
				color: rgba(0,0,0,0.3)
	.speaker-info
		flex: 1
		min-width: 0
		.name
			font-weight: 600
			font-size: 16px
			margin-bottom: 2px
		.speaker-role
			font-size: 13px
			color: $clr-secondary-text-light
			line-height: 1.3
			margin-bottom: 4px
		.speaker-attribution
			margin: 0 0 4px
			font-size: 11px
			line-height: 1.35
			color: $clr-secondary-text-light
			overflow-wrap: anywhere
		.biography
			font-size: 14px
			color: $clr-secondary-text-light
			display: -webkit-box
			-webkit-line-clamp: 1
			line-clamp: 1
			-webkit-box-orient: vertical
			overflow: hidden
			overflow-wrap: anywhere
			text-overflow: ellipsis
			margin-bottom: 4px
			.c-markdown-content
				font-size: inherit
				color: inherit
				line-height: 1.4
				p, ul, ol
					margin: 0.15em 0
					&:first-child
						margin-top: 0
					&:last-child
						margin-bottom: 0
		.sessions-list
			font-size: 13px
			color: $clr-secondary-text-light
			.session-title
				font-style: italic
	.view-all-speakers
		display: flex
		justify-content: center
		padding: 8px 16px 4px
		.view-all-speakers-link
			color: var(--pretalx-clr-primary, var(--clr-primary))
			font-size: 14px
			font-weight: 500
			line-height: 1.3
			text-decoration: none
			cursor: pointer
			&:hover, &:focus-visible
				text-decoration: underline
				outline: none
	.empty
		padding: 32px
		min-height: 400px
		text-align: center
		color: $clr-secondary-text-light
	.loading
		display: flex
		justify-content: center
		align-items: center
		padding: 24px 12px
		min-height: 64px
		color: var(--pretalx-clr-primary, #3aa57c)
		&.is-initial
			padding: 64px 12px
			min-height: 180px

@media (max-width: 600px)
	.c-speakers-list
		box-sizing: border-box
		&.is-embedded
			padding: 0 0.1rem
		.speakers-details
			padding-left: 0
			padding-right: 0
		.speakers-details .featured-speakers-grid
			width: 100%
			min-width: 0
			max-width: 100%
			justify-content: center
			gap: 12px
		.speakers-details .featured-speaker-stack
			min-width: 0
			max-width: 100%
		&:not(.is-embedded) .speakers-details .featured-speaker-stack
			max-width: 100%
		.speakers-details .featured-speaker-column
			min-width: 0
		.speakers-details .featured-speaker-card
			min-width: 0
			max-width: 100%
		.speakers-toolbar
			padding: 6px 0 0
			gap: 6px
			flex-wrap: nowrap
			.search-box
				order: 1
				flex: 1 1 auto
				min-width: 0
			.filter-btn.mobile-toggle-btn
				display: inline-flex
				order: 2
				flex: 0 0 auto
			.toolbar-filters,
			.toolbar-secondary
				display: none
				position: absolute
				top: calc(100% + 4px)
				z-index: 120
				padding: 8px
				background: #fff
				border: 1px solid #e5e5e5
				border-radius: 10px
				box-shadow: 0 10px 24px rgba(0, 0, 0, 0.12)
				width: max-content
				max-width: 94vw
				max-height: 70vh
				overflow-x: auto
				overflow-y: visible
				&.open
					display: flex
					flex-wrap: nowrap
					-webkit-overflow-scrolling: touch
					align-items: flex-start
			.toolbar-filters
				left: auto
				right: 0
			.toolbar-secondary
				right: 0
				left: auto
				> *
					min-width: 0
					flex: 0 0 auto
				.filter-btn,
				.dropdown-item
					white-space: nowrap
					overflow: hidden
					text-overflow: ellipsis
			.filter-group, .sort-group
				.dropdown-wrapper
					position: relative
					display: flex
					flex-direction: column
					align-items: stretch
			.filter-group, .sort-group, .view-toggle
				flex: 0 0 auto
			.dropdown-wrapper
				width: max-content
				max-width: 94vw
			.dropdown-menu
				position: static
				min-width: max-content
				max-width: 90vw
				max-height: none
				overflow: visible
				box-shadow: none
				border: 1px solid #e8e8e8
				border-radius: 8px
				background: #fff
				padding: 4px 0
		.backdrop
			z-index: 110

</style>
