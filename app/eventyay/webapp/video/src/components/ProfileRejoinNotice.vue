<template lang="pug">
.c-profile-rejoin-notice(v-if="visible", role="status")
	span {{ $t('Your public profile changed. Rejoin the call so other participants see the update.') }}
	.actions
		bunt-button.btn-rejoin(@click="rejoin") {{ $t('Rejoin') }}
		bunt-icon-button.btn-dismiss(:aria-label="$t('Close')", @click="visible = false") close
</template>
<script>
// Embedded meetings (BBB, Zoom, LoungeMesh) take the name only when joining.
export default {
	emits: ['rejoin'],
	data() {
		return {
			visible: false
		}
	},
	computed: {
		identityKey() {
			const preview = this.$store.state.user?.public_preview
			if (!preview) return null
			return JSON.stringify([
				preview.display_name || '',
				preview.avatar?.url || '',
				Boolean(preview.avatar?.default || preview.avatar?.identicon)
			])
		}
	},
	watch: {
		identityKey(value, previous) {
			if (previous != null && value !== previous) this.visible = true
		}
	},
	methods: {
		rejoin() {
			this.visible = false
			this.$emit('rejoin')
		}
	}
}
</script>
<style lang="stylus">
.c-profile-rejoin-notice
	position: absolute
	top: 8px
	left: 50%
	transform: translateX(-50%)
	z-index: 10
	display: flex
	align-items: center
	gap: 12px
	max-width: calc(100% - 16px)
	padding: 8px 8px 8px 16px
	border-radius: 4px
	background-color: $clr-white
	box-shadow: 0 2px 8px rgba(0, 0, 0, 0.3)
	font-size: 14px
	.actions
		display: flex
		align-items: center
		flex-shrink: 0
	.btn-rejoin
		themed-button-primary()
</style>
