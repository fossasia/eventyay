<template lang="pug">
.connection-lost-prompt(role="status", :class="{'is-inline': inline}", :aria-label="$t('Connection lost')")
	.connection-lost-body
		i.mdi.mdi-cloud-off-outline(aria-hidden="true")
		p.title {{ $t('Connection lost') }}
		bunt-button.btn-retry(icon="refresh", :disabled="busy", @click="retry") {{ busy ? $t('Retrying…') : $t('Retry') }}
		p.result(v-if="attemptFailed && !busy") {{ $t('Failed') }}
</template>
<script setup>
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useStore } from 'vuex'

const RETRY_FEEDBACK_MS = 800

const store = useStore()
defineProps({
	inline: {
		type: Boolean,
		default: false
	}
})
const emit = defineEmits(['retry'])
const showRetrying = ref(false)
const attemptFailed = ref(false)
const reloadAfterReconnect = ref(false)
const reconnecting = computed(() => store.state.reconnecting)
const busy = computed(() => showRetrying.value || reconnecting.value)
let feedbackTimer = null

watch(reconnecting, (now, was) => {
	if (was && !now && !showRetrying.value && !store.state.connected) attemptFailed.value = true
})

watch(() => store.state.connected, (now) => {
	if (!now || !reloadAfterReconnect.value) return
	reloadAfterReconnect.value = false
	emit('retry')
}, { flush: 'sync' })

function retry() {
	if (busy.value) return
	attemptFailed.value = false
	showRetrying.value = true
	clearTimeout(feedbackTimer)
	store.dispatch('offlineInput/retry').then((ok) => {
		if (ok) {
			reloadAfterReconnect.value = false
			attemptFailed.value = false
			emit('retry')
		} else if (store.state.connected && store.state.offlineInput?.pendingRun) {
			reloadAfterReconnect.value = false
			attemptFailed.value = true
		} else {
			reloadAfterReconnect.value = true
		}
	})
	feedbackTimer = setTimeout(() => {
		showRetrying.value = false
		if (store.state.connected && store.state.offlineInput?.pendingRun) {
			attemptFailed.value = true
		} else if (!store.state.connected && !store.state.reconnecting) {
			attemptFailed.value = true
		}
	}, RETRY_FEEDBACK_MS)
}

onBeforeUnmount(() => clearTimeout(feedbackTimer))
</script>
<style lang="stylus">
.connection-lost-prompt
	display: flex
	align-items: center
	justify-content: center
	background: transparent
	&:not(.is-inline)
		position: absolute
		inset: 0
		z-index: 20
	&.is-inline
		position: relative
		flex: none
		padding: 12px 8px
		z-index: 1
	.connection-lost-body
		display: flex
		flex-direction: column
		align-items: center
		gap: 10px
		text-align: center
		.mdi-cloud-off-outline
			font-size: 28px
			line-height: 1
			color: #64748b
		.title
			margin: 0
			font-size: 15px
			font-weight: 600
			line-height: 1.3
			color: #1e293b
		.result
			margin: 0
			font-size: 13px
			font-weight: 600
			line-height: 1.3
			color: #b91c1c
		.btn-retry
			themed-button-primary()
			height: 36px
			min-width: 104px
			margin-top: 4px
			padding: 0 16px
			border-radius: 6px
			font-weight: 600
			.bunt-icon
				font-size: 18px
				margin-right: 6px

.content-pending
	position: relative
	min-height: 280px
	flex: 1 1 auto
</style>
