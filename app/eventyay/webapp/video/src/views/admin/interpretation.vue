<template lang="pug">
.c-admin-interpretation
	.ui-page-header
		h1 {{ $t('Interpretation') }}
		organiser-module-nav
	.unauthorized-notice(v-if="isReady && !hasAccess")
		p {{ $t('You do not have permission to view interpretation settings.') }}
	.unauthorized-notice(v-else-if="!isPluginEnabled")
		p {{ $t('The interpretation plugin is not enabled for this event.') }}
	.ui-form-body(v-else)
		.config-shell
			.config-tabs(role="tablist")
				button.tab-btn(
					type="button",
					role="tab",
					:class="{active: section === 'rooms'}",
					:aria-selected="section === 'rooms'",
					@click="section = 'rooms'"
				) {{ $t('Rooms') }}
				button.tab-btn(
					type="button",
					role="tab",
					:class="{active: section === 'services'}",
					:aria-selected="section === 'services'",
					@click="section = 'services'"
				) {{ $t('Services') }}
			.tab-panels
				//- Reload rooms and statuses after a service connects, syncs or disconnects.
				.tab-content.rooms-panel(v-if="section === 'rooms'", role="tabpanel")
					.rooms-toolbar
						select.status-filter(v-model="statusFilter", :aria-label="$t('Filter by status')")
							option(value="all") {{ $t('All status') }}
							option(value="running") {{ $t('Running') }}
							option(value="idle") {{ $t('Idle') }}
							option(value="not-configured") {{ $t('Not configured') }}
						label.rooms-search
							i.mdi.mdi-magnify(aria-hidden="true")
							input(
								type="search",
								name="search",
								:placeholder="$t('Search rooms')",
								:aria-label="$t('Search rooms')",
								v-model="search"
							)
					InterpretationRooms(:search="search", :status-filter="statusFilter")
				.tab-content.services-panel(v-show="section === 'services'", role="tabpanel")
					.interpretation-frame-wrap
						iframe(ref="iframe", :src="iframeUrl", class="interpretation-iframe", @load="onIframeLoad")
</template>

<script setup>
import { computed, ref } from 'vue'
import { useRoute } from 'vue-router'
import { useStore } from 'vuex'
import { interpretationRouting } from 'lib/interpretation-api'
import InterpretationRooms from './InterpretationRooms.vue'
import OrganiserModuleNav from 'components/OrganiserModuleNav'

const route = useRoute()
const store = useStore()
const iframe = ref(null)
const section = ref('rooms')
const search = ref('')
const statusFilter = ref('all')

const isReady = computed(() => Boolean(
	window.eventyay?.hasOrganiserPermissions ||
	store.state.connected
))

const hasAccess = computed(() => Boolean(
	window.eventyay?.hasOrganiserPermissions ||
	store.getters['isAdminMode'] ||
	store.getters['hasPermission']?.('world:update')
))

const isPluginEnabled = computed(() => Boolean(store.getters['isInterpretationEnabled']))

const iframeUrl = computed(() => {
	if (!isPluginEnabled.value) return ''
	let url = window.eventyay?.interpretationUrl || ''
	if (!url) {
		const { organizer, event } = interpretationRouting(store)
		if (organizer && event) {
			url = `/video/plugins/${organizer}/${event}/interpretation/`
		}
	}
	if (url) {
		const params = new URLSearchParams()
		Object.keys(route.query).forEach((key) => {
			if (key === 'panel') return
			const value = route.query[key]
			if (value != null && value !== '') params.set(key, String(value))
		})
		params.set('panel', 'services')
		const queryStr = params.toString()
		url += url.includes('?') ? `&${queryStr}` : `?${queryStr}`
	}
	return url
})

const MOBILE_IFRAME_CSS = `
@media (max-width: 992px) {
  html body .interpretation-content,
  html body .tab-content,
  html body .container,
  html body .container-fluid {
    max-width: 100%;
    width: 100%;
    box-sizing: border-box;
    padding-left: 12px;
    padding-right: 12px;
    overflow-x: hidden;
  }
  html body .interpretation-service-card {
    flex-direction: column;
    align-items: stretch;
    gap: 12px;
    padding: 14px;
    max-width: 100%;
    box-sizing: border-box;
  }
  html body .interpretation-service-icon {
    margin-right: 0;
  }
  html body .interpretation-service-info {
    min-width: 0;
    max-width: 100%;
  }
  html body .interpretation-service-title {
    flex-wrap: wrap;
    gap: 6px;
  }
  html body .interpretation-service-actions {
    margin-left: 0;
    min-width: 0;
    width: 100%;
  }
  html body .interpretation-service-actions .btn {
    width: 100%;
  }
  html body .search-container,
  html body .rooms-search-bar {
    width: 100%;
    max-width: 100%;
    box-sizing: border-box;
  }
  html body .interpretation-rooms-controls {
    flex-direction: column;
    align-items: stretch;
    gap: 10px;
  }
  html body .rooms-filters {
    flex-wrap: wrap;
  }
  html body .table-responsive,
  html body table {
    display: block;
    width: 100%;
    overflow-x: auto;
    -webkit-overflow-scrolling: touch;
  }
}
`

function onIframeLoad() {
	const frame = iframe.value
	if (!frame) return
	try {
		const doc = frame.contentDocument
		if (!doc?.head) return
		if (doc.getElementById('eventyay-interpretation-mobile')) return
		const style = doc.createElement('style')
		style.id = 'eventyay-interpretation-mobile'
		style.textContent = MOBILE_IFRAME_CSS
		doc.head.appendChild(style)
	} catch (error) {
		console.warn('Could not inject interpretation mobile styles', error)
	}
}
</script>

<style lang="stylus">
.c-admin-interpretation
	display: flex
	flex-direction: column
	width: 100%
	min-width: 0
	height: 100%
	background-color: #ffffff
	overflow: hidden
	.ui-page-header
		flex: none
	.ui-form-body
		flex: 1 1 auto
		min-height: 0
		min-width: 0
		display: flex
		flex-direction: column
		overflow: hidden
		padding: 8px 44px 0
		box-sizing: border-box
		+below('m')
			padding: 8px 16px 0
	.config-shell
		display: flex
		flex-direction: column
		flex: 1 1 auto
		min-height: 0
		min-width: 0
		width: 100%
		max-width: 100%
	.config-tabs
		display: flex
		flex-wrap: wrap
		border-bottom: 1px solid #dddddd
		margin-bottom: 0
		gap: 2px
		position: relative
		z-index: 1
		flex: none
		.tab-btn
			background: transparent
			border: 1px solid transparent
			border-radius: 4px 4px 0 0
			padding: 10px 15px
			font-size: 14px
			font-weight: normal
			color: #337ab7
			cursor: pointer
			margin-bottom: -1px
			position: relative
			z-index: 0
			transition: background-color 0.15s ease, border-color 0.15s ease, color 0.15s ease
			&:hover, &:focus
				background-color: #eeeeee
				border-color: #eeeeee #eeeeee #dddddd
				color: #23527c
				text-decoration: none
			&.active
				color: #555555
				background-color: #ffffff
				border: 1px solid #dddddd
				border-bottom-color: #ffffff
				font-weight: normal
				cursor: default
				z-index: 2
		+below('m')
			width: 100%
			flex-wrap: nowrap
			.tab-btn
				flex: 1 1 0
				min-width: 0
				text-align: center
				padding: 10px 8px
	.tab-panels
		border: 1px solid #dddddd
		border-top: none
		border-radius: 0 0 5px 5px
		background-color: #ffffff
		flex: 1 1 auto
		min-height: 0
		min-width: 0
		display: flex
		flex-direction: column
		overflow: hidden
	.tab-content
		display: flex
		flex-direction: column
		flex: 1 1 auto
		min-height: 0
		min-width: 0
		overflow: hidden
		padding: 0
		box-sizing: border-box
	.rooms-toolbar
		display: flex
		align-items: center
		justify-content: flex-end
		gap: 8px
		flex-wrap: wrap
		padding: 8px 12px
		box-sizing: border-box
		flex: none
		.rooms-search
			display: inline-flex
			align-items: center
			gap: 8px
			flex: 0 1 260px
			max-width: 280px
			width: 100%
			height: 40px
			min-height: 40px
			max-height: 40px
			margin: 0
			padding: 0 12px
			border: 1px solid #c0c0c0
			border-radius: 4px
			background: #fff
			box-sizing: border-box
			.mdi
				flex: none
				display: flex
				align-items: center
				justify-content: center
				width: 18px
				height: 18px
				font-size: 18px
				line-height: 1
				color: #999
			input
				flex: 1 1 auto
				min-width: 0
				width: 100%
				height: 24px
				margin: 0
				padding: 0
				border: none
				outline: none
				background: transparent
				font-size: 14px
				line-height: 24px
				color: #222222
				appearance: none
				-webkit-appearance: none
				&::-webkit-search-decoration,
				&::-webkit-search-cancel-button,
				&::-webkit-search-results-button,
				&::-webkit-search-results-decoration
					-webkit-appearance: none
					display: none
				&::placeholder
					color: #999
					line-height: 24px
			&:focus-within
				border-color: #2185d0
				box-shadow: 0 0 0 1px #2185d0
		.status-filter
			flex: none
			height: 40px
			min-height: 40px
			min-width: 140px
			border: 1px solid #c0c0c0
			border-radius: 4px
			background-color: #ffffff
			color: #222222
			font-size: 14px
			line-height: 1.25
			padding: 0 28px 0 10px
			box-sizing: border-box
			appearance: none
			background-image: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='12' height='12' viewBox='0 0 24 24' fill='none' stroke='%23666666' stroke-width='2' stroke-linecap='round' stroke-linejoin='round'%3E%3Cpolyline points='6 9 12 15 18 9'%3E%3C/polyline%3E%3C/svg%3E")
			background-repeat: no-repeat
			background-position: right 10px center
			&:focus
				outline: none
				border-color: #2185d0
				box-shadow: 0 0 0 1px #2185d0
	.rooms-panel
		padding: 0
		overflow: hidden
		.c-interpretation-rooms
			flex: 1 1 auto
			min-height: 0
			overflow: hidden
	.services-panel
		padding: 0
		overflow: hidden

@css {
	@container admin-content (max-width: 720px) {
		.c-admin-interpretation .ui-form-body {
			padding: 8px 16px 0;
		}
		.c-admin-interpretation .config-tabs {
			width: 100%;
			flex-wrap: nowrap;
		}
		.c-admin-interpretation .config-tabs .tab-btn {
			flex: 1 1 0;
			min-width: 0;
			text-align: center;
			padding: 10px 8px;
		}
		.c-admin-interpretation .rooms-toolbar {
			flex-direction: column;
			align-items: stretch;
			padding: 12px 16px;
			gap: 10px;
		}
		.c-admin-interpretation .rooms-toolbar .rooms-search,
		.c-admin-interpretation .rooms-toolbar .status-filter {
			display: flex;
			flex: none;
			width: 100%;
			max-width: none;
			min-width: 0;
		}
	}
	@media (max-width: 720px) {
		.c-admin-interpretation .ui-form-body {
			padding: 8px 16px 0;
		}
		.c-admin-interpretation .rooms-toolbar {
			flex-direction: column;
			align-items: stretch;
			padding: 12px 16px;
			gap: 10px;
		}
		.c-admin-interpretation .rooms-toolbar .rooms-search,
		.c-admin-interpretation .rooms-toolbar .status-filter {
			display: flex;
			flex: none;
			width: 100%;
			max-width: none;
			min-width: 0;
		}
	}
}
.unauthorized-notice
	padding: 24px 44px
	color: #666666
	+below('m')
		padding: 16px 16px
.interpretation-frame-wrap
	flex: 1 1 auto
	min-height: 0
	min-width: 0
	width: 100%
	height: 100%
	overflow: hidden
	box-sizing: border-box
.interpretation-iframe
	width: 100%
	height: 100%
	min-height: 0
	border: none
	background-color: #ffffff
	display: block
</style>
