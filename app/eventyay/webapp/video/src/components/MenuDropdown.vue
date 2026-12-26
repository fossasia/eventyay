<template lang="pug">
.c-menu-dropdown
	.ui-background-blocker(v-if="blockBackground && modelValue", @click="$emit('update:modelValue', false)")
	slot(name="button", :toggle="toggle")
	.menu(v-if="modelValue", ref="menu")
		slot(name="menu")
</template>
<script>
// TODO destroy popper?
import { createPopper } from '@popperjs/core'

export default {
	props: {
		modelValue: Boolean,
		placement: {
			type: String,
			default: 'bottom'
		},
		strategy: {
			type: String,
			default: 'absolute'
		},
		offset: {
			type: Array,
			default: () => ([0, 0])
		},
		blockBackground: {
			type: Boolean,
			default: true
		}
	},
	emits: ['update:modelValue'],
	methods: {
		async toggle(event) {
			if (this.modelValue) {
				this.$emit('update:modelValue', false)
				return
			}
			this.$emit('update:modelValue', true)
			await this.$nextTick()
			const button = event.target.closest('.bunt-icon-button, .bunt-button') || event.target
			createPopper(button, this.$refs.menu, {
				placement: this.placement,
				strategy: this.strategy,
				modifiers: [
					{ name: 'preventOverflow', options: { padding: 8, altAxis: true } },
					{
						name: 'offset',
						options: {
							offset: this.offset,
						},
					},
				]
			})
		},
		close() {
			this.isOpen = false
		}
	}
}
</script>
<style lang="stylus">
.c-menu-dropdown
	.menu
		card()
		z-index: 850
		display: flex
		flex-direction: column
		min-width: unquote('min(240px, calc(100vw - 32px))')
		max-width: calc(100vw - 32px)
		max-height: calc(100dvh - 16px)
		overflow-y: auto
		box-sizing: border-box
		padding: 4px 0
		> *:not(.not-menu-item) // HACK
			flex: none
			min-height: 32px
			font-size: 16px
			line-height: 1.25
			padding: 6px 16px
			white-space: normal
			word-break: normal
			overflow-wrap: break-word
			user-select: none
			&:not(.divider)
				cursor: pointer
				&:hover
					background-color: var(--clr-input-primary-bg)
					color: var(--clr-input-primary-fg)
			&.divider
				font-size: 12px
				font-weight: 600
				border-bottom: border-separator()
</style>
