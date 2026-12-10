<template lang="pug">
.c-upload-button
	label(
		:for="id",
		:class="buttonClass",
		:aria-label="ariaLabel || _tooltip || undefined",
		v-tooltip="_tooltipBinding"
	)
		i.bunt-icon.mdi(v-if="iconClass", :class="iconClass")
		.bunt-button-content
			.bunt-button-text
				slot
		ripple-ink
	input(:id="id", type="file", @change="$emit('change', $event)", :accept="accept" :multiple="multiple")
</template>
<script>
import { v4 as uuid } from 'uuid'
import RippleInk from 'buntpapier/src/mixins/ripple-ink'
import iconHelper from 'buntpapier/src/helpers/icon'

export default {
	mixins: [
		RippleInk
	],
	props: {
		accept: String,
		multiple: Boolean,
		tooltip: String,
		ariaLabel: String,
		icon: String,
		errorMessage: {
			type: String,
			default: null
		},
		tooltipPlacement: {
			type: String,
			default: 'bottom'
		},
		tooltipFixed: {
			type: Boolean,
			default: false
		},
		tooltipOptions: Object
	},
	emits: ['change'],
	data() {
		return {
			id: 'file-input' + uuid() // we need to generate a unique id for label "for" to work with multiple existing upload inputs
		}
	},
	computed: {
		_tooltip() {
			return this.errorMessage ? this.errorMessage : this.tooltip
		},
		_tooltipBinding() {
			if (this.errorMessage) {
				return this.tooltipOptions || { text: this.errorMessage, placement: this.tooltipPlacement, fixed: this.tooltipFixed }
			}
			if (!this._tooltip) return false
			return this.tooltipOptions || { text: this._tooltip, placement: this.tooltipPlacement, fixed: this.tooltipFixed }
		},
		buttonClass() {
			return this.icon ? 'bunt-icon-button' : 'bunt-button'
		},
		iconClass() {
			if (!this.icon) return
			return iconHelper.getClass(this.icon)
		}
	}
}
</script>
<style lang="stylus">
.c-upload-button
	input
		display: none
	.bunt-icon-button
		pointer-events: auto
		position: relative
		top: 0
		left: 0
		transform: none
		height: 100%
		width: 100%
</style>
