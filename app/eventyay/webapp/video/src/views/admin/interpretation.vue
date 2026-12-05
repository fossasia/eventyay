<template lang="pug">
.c-admin-interpretation
	.ui-page-header
		h1 {{ $t('Interpretation') }}
		organiser-module-nav
	bunt-progress-circular(size="huge", v-if="!isReady")
	.unauthorized-notice(v-else-if="!hasAccess")
		p {{ $t('You do not have permission to view interpretation settings.') }}
	.unauthorized-notice(v-else-if="!isPluginEnabled")
		p {{ $t('The interpretation plugin is not enabled for this event.') }}
	.interpretation-frame-wrap(v-else)
		iframe(ref="iframe", :src="iframeUrl", class="interpretation-iframe", @load="onIframeLoad")
</template>

<script setup>
import { computed, ref } from 'vue'
import { useRoute } from 'vue-router'
import { useStore } from 'vuex'
import { interpretationRouting } from 'lib/interpretation-api'
import OrganiserModuleNav from 'components/OrganiserModuleNav'

const route = useRoute()
const store = useStore()
const iframe = ref(null)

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
		const queryStr = Object.keys(route.query).map(key => `${key}=${route.query[key]}`).join('&')
		if (queryStr) {
			url += url.includes('?') ? `&${queryStr}` : `?${queryStr}`
		}
		// Do not forward URL hashes into the plugin iframe. Fragment ids like
		// #rooms / #room-N cause the embedded document to jump down the page.
		// Room deep-links already use the ?room= query param.
	}
	return url
})

const MOBILE_IFRAME_CSS = `
@media (max-width: 992px) {
  .interpretation-content,
  .tab-content,
  .container,
  .container-fluid {
    max-width: 100% !important;
    width: 100% !important;
    box-sizing: border-box !important;
    padding-left: 12px !important;
    padding-right: 12px !important;
    overflow-x: hidden !important;
  }
  .interpretation-service-card {
    flex-direction: column !important;
    align-items: stretch !important;
    gap: 12px !important;
    padding: 14px !important;
    max-width: 100% !important;
    box-sizing: border-box !important;
  }
  .interpretation-service-icon {
    margin-right: 0 !important;
  }
  .interpretation-service-info {
    min-width: 0 !important;
    max-width: 100% !important;
  }
  .interpretation-service-title {
    flex-wrap: wrap !important;
    gap: 6px !important;
  }
  .interpretation-service-actions {
    margin-left: 0 !important;
    min-width: 0 !important;
    width: 100% !important;
  }
  .interpretation-service-actions .btn {
    width: 100% !important;
  }
  .search-container,
  .rooms-search-bar {
    width: 100% !important;
    max-width: 100% !important;
    box-sizing: border-box !important;
  }
  .interpretation-rooms-controls {
    flex-direction: column !important;
    align-items: stretch !important;
    gap: 10px !important;
  }
  .rooms-filters {
    flex-wrap: wrap !important;
  }
  .table-responsive,
  table {
    display: block !important;
    width: 100% !important;
    overflow-x: auto !important;
    -webkit-overflow-scrolling: touch !important;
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
		// Cross-origin frames cannot be styled from the parent.
		console.warn('Could not inject interpretation mobile styles', error)
	}
}
</script>

<style scoped>
.c-admin-interpretation {
	display: flex;
	flex-direction: column;
	width: 100%;
	min-width: 0;
	height: 100%;
	background-color: #ffffff;
	overflow: hidden;
}
.c-admin-interpretation :deep(.ui-page-header) {
	padding: 12px 44px 0 44px;
	margin-bottom: 0;
	min-height: 44px;
	background-color: #ffffff;
}
@media (max-width: 992px) {
	.c-admin-interpretation :deep(.ui-page-header) {
		padding: 12px 15px 8px 15px;
	}
}
.unauthorized-notice {
	padding: 24px 15px;
	color: #64748b;
}
.interpretation-frame-wrap {
	flex: 1 1 auto;
	min-height: 0;
	min-width: 0;
	width: 100%;
	overflow: hidden;
}
.interpretation-iframe {
	width: 100%;
	height: 100%;
	border: none;
	background-color: #ffffff;
	display: block;
}
</style>
