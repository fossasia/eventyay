<template lang="pug">
.c-admin-interpretation
	.ui-page-header
		h1 {{ $t('Interpretation') }}
		organiser-module-nav
	.content-pending(v-if="showConnectionLost && !isReady")
		connection-lost-prompt(@retry="retryReady")
	.unauthorized-notice(v-else-if="isReady && !hasAccess")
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
import ConnectionLostPrompt from 'components/ConnectionLostPrompt'
import OrganiserModuleNav from 'components/OrganiserModuleNav'

const route = useRoute()
const store = useStore()
const iframe = ref(null)
const showConnectionLost = computed(() => store.state.showConnectionLost)

function retryReady() {}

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
	padding: 12px 44px 16px 44px;
	margin-bottom: 8px;
	min-height: 44px;
	background-color: #ffffff;
}
@media (max-width: 992px) {
	.c-admin-interpretation :deep(.ui-page-header) {
		padding: 12px 16px 12px 16px;
		margin-bottom: 4px;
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
	padding-top: 8px;
	box-sizing: border-box;
}
.interpretation-iframe {
	width: 100%;
	height: 100%;
	border: none;
	background-color: #ffffff;
	display: block;
}
</style>
