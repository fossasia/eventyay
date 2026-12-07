<template lang="pug">
.c-mainconfig
	.ui-page-header
		h1 {{ $t('Settings') }}
		.actions
			organiser-module-nav
	scrollbars(y)
		.content-pending(v-if="showConnectionLost && !loaded && !error")
			connection-lost-prompt(@retry="retryFetch")
		.config-error(v-else-if="error && !loaded")
			.error-message {{ $t('We could not fetch the current configuration.') }}
			bunt-button.btn-retry(@click="retryFetch") {{ $t('Retry') }}
		.ui-form-body(v-if="loaded")
			.config-shell
				.config-tabs(role="tablist")
					button.tab-btn(type="button", role="tab", v-if="hasGeneral", :class="{active: activeTab === 'general'}", @click="activeTab = 'general'") {{ $t('General & Live Features') }}
					button.tab-btn(type="button", role="tab", v-if="hasInterpretation", :class="{active: activeTab === 'interpretation'}", @click="activeTab = 'interpretation'") {{ $t('Interpretation') }}
					button.tab-btn(type="button", role="tab", v-if="hasBBB", :class="{active: activeTab === 'bbb'}", @click="activeTab = 'bbb'") {{ $t('BigBlueButton') }}
					button.tab-btn(type="button", role="tab", v-if="hasZoom", :class="{active: activeTab === 'zoom'}", @click="activeTab = 'zoom'") {{ $t('Zoom') }}
					button.tab-btn(type="button", role="tab", v-if="hasJitsi", :class="{active: activeTab === 'jitsi'}", @click="activeTab = 'jitsi'") {{ $t('Jitsi Meet') }}
					button.tab-btn(type="button", role="tab", v-if="hasJanus", :class="{active: activeTab === 'janus'}", @click="activeTab = 'janus'") {{ $t('Janus WebRTC') }}
					button.tab-btn(type="button", role="tab", v-if="hasStage", :class="{active: activeTab === 'stages'}", @click="activeTab = 'stages'") {{ $t('Stages & Streams') }}
				.tab-panels
					.tab-content(v-if="hasGeneral", v-show="activeTab === 'general'")
						h2 {{ $t('Live platform features') }}
						bunt-checkbox.feature-checkbox(v-model="config.live_features.chat_rooms", name="enable_chat_rooms")
							span.checkbox-label-content
								span.label-text {{ $t('Enable Chat Rooms') }}
								span.experimental-badge {{ $t('Experimental') }}
						bunt-checkbox.feature-checkbox(v-model="config.live_features.kiosks", name="enable_kiosks")
							span.checkbox-label-content
								span.label-text {{ $t('Enable Kiosks') }}
								span.experimental-badge {{ $t('Experimental') }}
						bunt-checkbox.feature-checkbox(v-model="config.live_features.direct_messaging", name="enable_direct_messaging")
							span.checkbox-label-content
								span.label-text {{ $t('Enable Direct messaging') }}
								span.experimental-badge {{ $t('Experimental') }}
						bunt-checkbox.feature-checkbox(v-model="config.live_features.announcements", name="allow_announcements")
							span.checkbox-label-content
								span.label-text {{ $t('Allow Announcements') }}
								span.experimental-badge {{ $t('Experimental') }}
						h2 {{ $t('Tracking and statistics') }}
						bunt-checkbox(v-model="config.track_room_views", :label="$t('Track room views')", name="track_room_views")
						bunt-checkbox(v-model="config.track_video_event_views", :label="$t('Track video event views')", name="track_video_event_views")
					.tab-content(v-if="hasBBB", v-show="activeTab === 'bbb'")
						h2 {{ $t('Settings for newly-created BBB rooms') }}
						bunt-checkbox(v-model="config.bbb_defaults.record", :label="$t('Allow recording')", name="record")
						bunt-checkbox(v-model="config.bbb_defaults.hide_presentation", :label="$t('Hide presentation when users join')", name="hide_presentation")
						bunt-checkbox(v-model="config.bbb_defaults.waiting_room", :label="$t('Put new users in waiting room first (needs to be set before first join)')", name="waiting_room")
						bunt-checkbox(v-model="config.bbb_defaults.auto_microphone", :label="$t('Auto-join users with microphone on (skip dialog asking how to join)')", name="auto_microphone")
						bunt-checkbox(v-model="config.bbb_defaults.auto_camera", :label="$t('Auto-join users with camera on')", name="auto_camera")
						bunt-checkbox(v-model="config.bbb_defaults.bbb_mute_on_start", :label="$t('Auto-mute users')", name="bbb_mute_on_start")
						bunt-checkbox(v-model="config.bbb_defaults.bbb_disable_cam", :label="$t('Disable camera for non-moderators')", name="bbb_disable_cam")
						bunt-checkbox(v-model="config.bbb_defaults.bbb_disable_chat", :label="$t('Disable public chat for non-moderators')", name="bbb_disable_chat")
					.tab-content(v-if="hasZoom", v-show="activeTab === 'zoom'")
						h2 {{ $t('Settings for newly-created Zoom rooms') }}
						bunt-checkbox(v-model="config.zoom_defaults.disable_chat", :label="$t('Disable Zoom in-meeting chat')", name="zoom_disable_chat")
						bunt-checkbox(v-model="config.zoom_defaults.enable_platform_chat", :label="$t('Enable platform chat sidebar by default')", name="zoom_enable_platform_chat")
						bunt-checkbox(v-model="config.zoom_defaults.enable_platform_qa", :label="$t('Enable platform Q&A by default')", name="zoom_enable_platform_qa")
						bunt-checkbox(v-model="config.zoom_defaults.enable_platform_polls", :label="$t('Enable platform polls by default')", name="zoom_enable_platform_polls")
					.tab-content(v-if="hasJitsi", v-show="activeTab === 'jitsi'")
						h2 {{ $t('Settings for newly-created Jitsi Meet rooms') }}
						bunt-checkbox(v-model="config.jitsi_defaults.waiting_room", :label="$t('Put new users in waiting room first (needs to be set before first join)')", name="jitsi_waiting_room")
						bunt-checkbox(v-model="config.jitsi_defaults.start_with_audio_muted", :label="$t('Auto-mute users on join')", name="jitsi_start_with_audio_muted")
						bunt-checkbox(v-model="config.jitsi_defaults.start_with_video_muted", :label="$t('Auto-disable camera on join')", name="jitsi_start_with_video_muted")
						bunt-checkbox(v-model="config.jitsi_defaults.record", :label="$t('Allow recording')", name="jitsi_record")
						bunt-checkbox(v-model="config.jitsi_defaults.livestreaming", :label="$t('Allow livestreaming')", name="jitsi_livestreaming")
						bunt-checkbox(v-model="config.jitsi_defaults.disable_cam", :label="$t('Disable camera for non-moderators')", name="jitsi_disable_cam")
						bunt-checkbox(v-model="config.jitsi_defaults.disable_chat", :label="$t('Disable public chat for non-moderators')", name="jitsi_disable_chat")
						bunt-checkbox(v-model="config.jitsi_defaults.require_display_name", :label="$t('Require display name to join')", name="jitsi_require_display_name")
					.tab-content(v-if="hasJanus", v-show="activeTab === 'janus'")
						h2 {{ $t('Settings for newly-created Janus WebRTC rooms') }}
						bunt-checkbox(v-model="config.janus_defaults.waiting_room", :label="$t('Put new users in waiting room first')", name="janus_waiting_room")
						bunt-checkbox(v-model="config.janus_defaults.start_with_audio_muted", :label="$t('Auto-mute users on join')", name="janus_start_with_audio_muted")
						bunt-checkbox(v-model="config.janus_defaults.start_with_video_muted", :label="$t('Auto-disable camera on join')", name="janus_start_with_video_muted")
						bunt-checkbox(v-model="config.janus_defaults.disable_cam", :label="$t('Disable camera for non-moderators')", name="janus_disable_cam")
						bunt-checkbox(v-model="config.janus_defaults.disable_chat", :label="$t('Disable public chat for non-moderators')", name="janus_disable_chat")
					.tab-content(v-if="hasStage", v-show="activeTab === 'stages'")
						h2 {{ $t('Settings for stages') }}
						bunt-input-outline-container(:label="$t('hls.js config')", :class="{error: v$.hlsConfig.$invalid}")
							template(#default="{focus, blur}")
								textarea(@focus="focus", @blur="blur", v-model="hlsConfig")
						.json-error-message(v-if="v$.hlsConfig.$invalid") {{ v$.hlsConfig.$errors[0]?.$message || $t('Invalid JSON') }}
					.tab-content(v-if="hasInterpretation", v-show="activeTab === 'interpretation'")
						h2 {{ $t('Enable Interpretation') }}
						bunt-checkbox(v-model="config.interpretation.is_enabled", :label="$t('Enable live interpretation for this event')", name="interpretation_is_enabled")
						bunt-checkbox(v-model="config.interpretation.use_plugin_streams", :label="$t('Use plugin language streams in the video room')", name="interpretation_use_plugin_streams")
						p.help-block(v-if="config.interpretation.use_plugin_streams", style="margin-left: 32px; color: #64748b; font-size: 13px; max-width: 600px; line-height: 1.4;") {{ $t('When enabled, the video room audio translation dropdown reads language streams from this plugin instead of the core video room module.') }}
			.ui-form-actions
				.errors(v-if="error || validationErrors.length") {{ error || validationErrors.join(', ') }}
				bunt-button.btn-save(@click="save", :loading="saving", :error-message="error") {{ $t('Save') }}
</template>
<script setup>
import { ref, computed, watch, onMounted, getCurrentInstance } from 'vue'
import { useStore } from 'vuex'
import { useVuelidate } from '@vuelidate/core'
import api from 'lib/api'
import i18n from 'i18n'
import { required, integer, isJson, url } from 'lib/validators'
import OrganiserModuleNav from 'components/OrganiserModuleNav'
import ConnectionLostPrompt from 'components/ConnectionLostPrompt'

const store = useStore()
const loaded = ref(false)
const connected = computed(() => store.state.connected)
const showConnectionLost = computed(() => store.state.showConnectionLost)

const videoProviders = computed(() => store.state.world?.video_providers || window.eventyay?.video_providers || {})

const isProviderEnabledForOrganizer = (provId) => {
	const prov = videoProviders.value[provId]
	if (prov === undefined) return true
	if (prov === false) return false
	return prov.organizer !== false
}

const hasGeneral = computed(() => Boolean(store.getters['hasPermission']?.('world:update') || store.getters['isAdminMode']))
const hasBBB = computed(() => Boolean((store.getters['hasPermission']?.('world:rooms.create.bbb') || store.getters['hasPermission']?.('world:rooms.create.stage') || store.getters['isAdminMode']) && isProviderEnabledForOrganizer('bbb')))
const hasZoom = computed(() => Boolean((store.getters['hasPermission']?.('world:rooms.create.bbb') || store.getters['hasPermission']?.('world:rooms.create.stage') || store.getters['isAdminMode']) && isProviderEnabledForOrganizer('zoom')))
const hasJitsi = computed(() => Boolean((store.getters['hasPermission']?.('world:rooms.create.jitsi') || store.getters['hasPermission']?.('world:rooms.create.stage') || store.getters['isAdminMode']) && isProviderEnabledForOrganizer('jitsi')))
const hasJanus = computed(() => Boolean((store.getters['hasPermission']?.('world:rooms.create.chat') || store.getters['hasPermission']?.('world:rooms.create.stage') || store.getters['isAdminMode']) && isProviderEnabledForOrganizer('janus')))
const hasStage = computed(() => Boolean(store.getters['hasPermission']?.('world:rooms.create.stage') || store.getters['isAdminMode']))
const hasInterpretation = computed(() => Boolean(window.eventyay?.plugins?.some(p => p.includes('interpretation'))))

const defaultTab = computed(() => {
	if (hasGeneral.value) return 'general'
	if (hasInterpretation.value) return 'interpretation'
	if (hasBBB.value) return 'bbb'
	if (hasZoom.value) return 'zoom'
	if (hasJitsi.value) return 'jitsi'
	if (hasJanus.value) return 'janus'
	if (hasStage.value) return 'stages'
	return 'general'
})
const activeTab = ref(defaultTab.value)

watch([hasGeneral, hasBBB, hasZoom, hasJitsi, hasJanus, hasStage], () => {
	const validTabs = []
	if (hasGeneral.value) validTabs.push('general')
	if (hasInterpretation.value) validTabs.push('interpretation')
	if (hasBBB.value) validTabs.push('bbb')
	if (hasZoom.value) validTabs.push('zoom')
	if (hasJitsi.value) validTabs.push('jitsi')
	if (hasJanus.value) validTabs.push('janus')
	if (hasStage.value) validTabs.push('stages')
	if (!validTabs.includes(activeTab.value)) {
		activeTab.value = validTabs[0] || 'general'
	}
})

const config = ref({
	conftool_url: '',
	conftool_password: '',
	track_room_views: true,
	track_video_event_views: true,
	live_features: {
		chat_rooms: false,
		kiosks: false,
		direct_messaging: false,
		announcements: false
	},
	bbb_defaults: {
		record: false,
		hide_presentation: false,
		waiting_room: false,
		auto_microphone: false,
		auto_camera: false,
		bbb_mute_on_start: false,
		bbb_disable_cam: false,
		bbb_disable_chat: false
	},
	jitsi_defaults: {
		waiting_room: false,
		start_with_audio_muted: false,
		start_with_video_muted: false,
		record: false,
		livestreaming: false,
		disable_cam: false,
		disable_chat: false,
		require_display_name: false
	},
	janus_defaults: {
		waiting_room: false,
		start_with_audio_muted: false,
		start_with_video_muted: false,
		disable_cam: false,
		disable_chat: false
	},
	zoom_defaults: {
		disable_chat: false,
		enable_platform_chat: true,
		enable_platform_qa: false,
		enable_platform_polls: false
	},
	interpretation: {
		is_enabled: false,
		use_plugin_streams: false
	}
})
const hlsConfig = ref('')
const saving = ref(false)
const error = ref(null)
const instance = getCurrentInstance()
const features = instance?.proxy?.$features

const validationErrors = computed(() => v$.value.$errors?.map(e => e.$message) || [])

// Validation rules
const rules = computed(() => ({
	config: {
		...(features?.enabled('conftool') && config.value?.conftool_url ? {
			conftool_url: { url: url(i18n.t('Conftool URL must be a URL')) }
		} : {})
	},
	hlsConfig: { isJson: isJson(i18n.t('Invalid JSON')) }
}))

const v$ = useVuelidate(rules, { config, hlsConfig })

async function fetchConfig() {
	try {
		const data = await api.call('world.config.get')
		data.bbb_defaults = Object.assign({
			record: false,
			hide_presentation: false,
			waiting_room: false,
			auto_microphone: false,
			auto_camera: false,
			bbb_mute_on_start: false,
			bbb_disable_cam: false,
			bbb_disable_chat: false
		}, data.bbb_defaults || {})
		data.jitsi_defaults = Object.assign({
			waiting_room: false,
			start_with_audio_muted: false,
			start_with_video_muted: false,
			record: false,
			livestreaming: false,
			disable_cam: false,
			disable_chat: false,
			require_display_name: false
		}, data.jitsi_defaults || {})
		data.janus_defaults = Object.assign({
			waiting_room: false,
			start_with_audio_muted: false,
			start_with_video_muted: false,
			disable_cam: false,
			disable_chat: false
		}, data.janus_defaults || {})
		data.zoom_defaults = Object.assign({
			disable_chat: false,
			enable_platform_chat: true,
			enable_platform_qa: false,
			enable_platform_polls: false
		}, data.zoom_defaults || {})
		config.value = {
			...data,
			track_video_event_views: data.track_video_event_views ?? data.track_event_views ?? data.track_world_views ?? true,
			live_features: Object.assign({
				chat_rooms: false,
				kiosks: false,
				direct_messaging: false,
				announcements: false
			}, data.live_features || {}),
			interpretation: {
				is_enabled: false,
				use_plugin_streams: false
			}
		}
		hlsConfig.value = data.video_player?.['hls.js'] ? JSON.stringify(data.video_player['hls.js'], null, 2) : ''
		if (window.eventyay?.interpretation) {
			config.value.interpretation.is_enabled = Boolean(window.eventyay.interpretation.isEnabled)
			config.value.interpretation.use_plugin_streams = Boolean(window.eventyay.interpretation.usePluginStreams)
		} else if (hasInterpretation.value && window.eventyay?.interpretationUrl) {
			try {
				const response = await fetch(window.eventyay.interpretationUrl, { credentials: 'same-origin' })
				if (response.ok) {
					const html = await response.text()
					const parser = new DOMParser()
					const doc = parser.parseFromString(html, 'text/html')
					config.value.interpretation.is_enabled = doc.querySelector('input[name="interpretation-interpretation_is_enabled"]')?.checked || false
					config.value.interpretation.use_plugin_streams = doc.querySelector('input[name="interpretation-interpretation_use_plugin_streams"]')?.checked || false
				}
			} catch (e) {
				console.error('Failed to fetch interpretation settings', e)
			}
		}
		loaded.value = true
	} catch (e) {
		error.value = e.message || e.toString()
		console.error(e)
	}
}

function retryFetch() {
	error.value = null
	fetchConfig()
}

onMounted(() => {
	if (store.state.connected) {
		fetchConfig()
	} else {
		const unwatch = store.watch(
			state => state.connected,
			connected => {
				if (connected) {
					fetchConfig()
					unwatch()
				}
			}
		)
	}
})

async function save() {
	v$.value.$touch()
	if (v$.value.$invalid) return
	if (!config.value) return
	saving.value = true
	try {
		const patch = {}
		if (hasGeneral.value) {
			patch.track_room_views = Boolean(config.value.track_room_views)
			patch.track_event_views = Boolean(config.value.track_video_event_views)
			patch.track_video_event_views = Boolean(config.value.track_video_event_views)
			patch.live_features = {
				chat_rooms: Boolean(config.value.live_features?.chat_rooms),
				kiosks: Boolean(config.value.live_features?.kiosks),
				direct_messaging: Boolean(config.value.live_features?.direct_messaging),
				announcements: config.value.live_features?.announcements !== false
			}
			if (features?.enabled('conftool')) {
				patch.conftool_url = config.value.conftool_url || ''
				patch.conftool_password = config.value.conftool_password || ''
			}
		}
		if (hasBBB.value) {
			patch.bbb_defaults = config.value.bbb_defaults
		}
		if (hasZoom.value) {
			patch.zoom_defaults = config.value.zoom_defaults
		}
		if (hasJitsi.value) {
			patch.jitsi_defaults = config.value.jitsi_defaults
		}
		if (hasJanus.value) {
			patch.janus_defaults = config.value.janus_defaults
		}
		if (hasStage.value) {
			if (hlsConfig.value && hlsConfig.value.trim()) {
				patch.video_player = { 'hls.js': JSON.parse(hlsConfig.value.trim()) }
			} else {
				patch.video_player = null
			}
		}
		const updated = await api.call('world.config.patch', patch)
		if (hasInterpretation.value && window.eventyay?.interpretationUrl) {
			const csrfToken = window.eventyay?.csrfToken || document.cookie.split('; ').find(row => row.startsWith('eventyay_csrftoken='))?.split('=')[1]
			const formData = new URLSearchParams()
			if (csrfToken) formData.append('csrfmiddlewaretoken', csrfToken)
			formData.append('interpretation_event_settings_save', '1')
			if (config.value.interpretation.is_enabled) formData.append('interpretation-interpretation_is_enabled', 'on')
			if (config.value.interpretation.use_plugin_streams) formData.append('interpretation-interpretation_use_plugin_streams', 'on')
			
			const resp = await fetch(window.eventyay.interpretationUrl, {
				method: 'POST',
				credentials: 'same-origin',
				headers: {
					'Content-Type': 'application/x-www-form-urlencoded',
					...(csrfToken ? {'X-CSRFToken': csrfToken} : {})
				},
				body: formData.toString()
			})
			if (!resp.ok) {
				throw new Error(`Failed to save interpretation settings: ${resp.status} ${resp.statusText}`)
			}
			if (window.eventyay?.interpretation) {
				window.eventyay.interpretation.isEnabled = config.value.interpretation.is_enabled
				window.eventyay.interpretation.usePluginStreams = config.value.interpretation.use_plugin_streams
			}
		}
		if (store.state.world && patch.live_features) {
			store.state.world.live_features = patch.live_features
		}
	} catch (e) {
		console.error(e.apiError || e)
		error.value = e.apiError?.code || e.message || e.toString()
	} finally {
		saving.value = false
	}
}
</script>
<style lang="stylus">
.c-mainconfig
	flex: auto
	display: flex
	flex-direction: column
	min-height: 0
	height: 100%
	background-color: $clr-white
	.ui-page-header
		flex: none
		position: sticky
		top: 0
		z-index: 10
		background-color: $clr-white
	> .c-scrollbars
		flex: auto
		min-height: 0
	.config-error
		display: flex
		flex-direction: column
		align-items: center
		justify-content: center
		padding: 40px 20px
		gap: 16px
		.error-message
			color: $clr-danger
			font-size: 16px
			font-weight: 500
	.config-shell
		display: flex
		flex-direction: column
		width: 100%
	.config-tabs
		display: flex
		flex-wrap: wrap
		border-bottom: 1px solid #dddddd
		margin-bottom: 0
		gap: 2px
		position: relative
		z-index: 1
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
	.tab-panels
		border: 1px solid #dddddd
		border-top: none
		border-radius: 0 0 5px 5px
		padding: 20px
		background-color: #ffffff
		margin-bottom: 0
	.tab-content
		display: flex
		flex-direction: column
		h2, h3
			font-size: 18px
			font-weight: 600
			color: #1e293b
			margin: 0 0 12px 0
			padding-bottom: 6px
			border-bottom: 1px solid #e7e7e7
			&:not(:first-child)
				margin-top: 20px
		.feature-checkbox, .bunt-checkbox
			margin-left: 8px
			margin-bottom: 10px
	.feature-checkbox
		margin-bottom: 6px
		label
			display: inline-flex
			align-items: center
		.checkbox-label-content
			display: inline-flex
			align-items: center
			gap: 8px
			user-select: none
		.experimental-badge
			display: inline-flex
			align-items: center
			font-size: 11px
			font-weight: 600
			letter-spacing: 0.03em
			text-transform: uppercase
			padding: 2px 7px
			border-radius: 10px
			background-color: #fef3c7
			color: #b45309
			border: 1px solid #fde68a
			line-height: 1.2
	.ui-form-actions
		position: static
	.bunt-input-outline-container
		margin-top: 16px
		&.error
			label
				color: $clr-danger
			.outline
				stroke: $clr-danger
				stroke-width: 2px
		textarea
			background-color: transparent
			border: none
			outline: none
			resize: vertical
			min-height: 120px
			padding: 0 8px
	.json-error-message
		color: $clr-danger
		margin: 4px
</style>
