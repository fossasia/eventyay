<template lang="pug">
.c-call-connection-state(:class="[`size-${size}`, `mode-${mode}`]", role="status")
	.state-inner
		bunt-progress-circular(v-if="mode === 'connecting'", size="small")
		.mdi.mdi-alert-circle-outline.state-icon--error(v-else, aria-hidden="true")
		p.state-title {{ displayTitle }}
		p.state-detail(v-if="displayDetail") {{ displayDetail }}
		bunt-button.retry-btn(v-if="mode === 'error' && showRetry", @click="$emit('retry')") {{ retryButtonLabel }}
</template>
<script>
export default {
	name: 'CallConnectionState',
	props: {
		mode: {
			type: String,
			required: true,
			validator: (v) => v === 'connecting' || v === 'error',
		},
		title: {
			type: String,
			default: '',
		},
		detail: {
			type: String,
			default: '',
		},
		size: {
			type: String,
			default: 'normal',
		},
		showRetry: {
			type: Boolean,
			default: true,
		},
		retryLabel: {
			type: String,
			default: '',
		},
	},
	emits: ['retry'],
	computed: {
		displayTitle() {
			if (this.title) return this.title
			if (this.mode === 'error') return this.$t('Stream connection failed')
			return this.$t('Connecting…')
		},
		displayDetail() {
			return this.detail || ''
		},
		retryButtonLabel() {
			return this.retryLabel || this.$t('Retry')
		},
	},
}
</script>
<style lang="stylus">
.c-call-connection-state
	position: absolute
	inset: 0
	z-index: 10
	display: flex
	align-items: center
	justify-content: center
	background-color: #111827
	padding: 24px
	box-sizing: border-box

	.state-inner
		display: flex
		flex-direction: column
		align-items: center
		justify-content: center
		text-align: center
		gap: 16px
		max-width: 480px

	.state-title
		margin: 0
		font-size: 16px
		font-weight: 600
		color: #f8fafc

	.state-detail
		margin: 0
		font-size: 14px
		line-height: 1.45
		color: #94a3b8
		max-width: 480px

	.state-icon--error
		font-size: 48px
		color: #ef4444

	.retry-btn
		themed-button-primary()

	&.size-tiny
		display: none
</style>