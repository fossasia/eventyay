<template lang="pug">
.c-grid-schedule-break(:style="style")
	.break-content
		span.time-range {{ timeRangeLabel }}
		span.separator(aria-hidden="true") ·
		span.title {{ getLocalizedString(session.title) }}
		span.duration-chip(v-if="durationLabel") {{ durationLabel }}
</template>
<script>
import { getLocalizedString, getPrettyDuration, getSessionTime } from '../utils'

export default {
	props: {
		session: {
			type: Object,
			required: true,
		},
		timezone: {
			type: String,
			required: true,
		},
		hasAmPm: Boolean,
		style: {
			type: [Object, String],
			default: null,
		},
	},
	computed: {
		timeRangeLabel () {
			const start = getSessionTime({ start: this.session.start }, this.timezone, null, this.hasAmPm)
			const end = this.session.end
				? getSessionTime({ start: this.session.end }, this.timezone, null, this.hasAmPm)
				: null
			if (!end) {
				return start.ampm ? `${start.time} ${start.ampm}` : start.time
			}
			if (start.ampm && end.ampm) {
				return start.ampm === end.ampm
					? `${start.time} – ${end.time} ${end.ampm}`
					: `${start.time} ${start.ampm} – ${end.time} ${end.ampm}`
			}
			return `${start.time} – ${end.time}`
		},
		durationLabel () {
			return this.session.end ? getPrettyDuration(this.session.start, this.session.end) : ''
		},
	},
	methods: {
		getLocalizedString,
	},
}
</script>
<style lang="stylus">
// Grid breaks are plain divs, not Session.vue instances. Keep card layout here so
// styles always ship with the grid chunk (same pattern as schedule-editor isbreak).
.c-grid-schedule-break
	z-index: 10
	display: flex
	align-items: center
	justify-content: center
	min-height: 44px
	overflow: hidden
	color: var(--pretalx-clr-text, rgb(13 15 16))
	position: relative
	font-size: 13px
	border-radius: 6px
	border: border-separator()
	border-left: 4px solid $clr-grey-500
	background-color: $clr-white
	box-sizing: border-box
	.break-content
		display: flex
		align-items: center
		justify-content: center
		flex-wrap: wrap
		gap: 6px
		padding: 6px 10px
		min-width: 0
		text-align: center
		.time-range
			display: inline-flex
			align-items: center
			height: 20px
			font-size: 12px
			font-weight: 500
			line-height: 1
			white-space: nowrap
			font-variant-numeric: tabular-nums
		.separator
			color: $clr-secondary-text-light
		.title
			font-size: 13px
			font-weight: 500
			color: $clr-secondary-text-light
		.duration-chip
			display: inline-flex
			align-items: center
			justify-content: center
			height: 20px
			box-sizing: border-box
			padding: 0 7px
			border-radius: 999px
			background-color: $clr-grey-100
			color: $clr-secondary-text-light
			font-size: 10px
			font-weight: 500
			line-height: 1
			white-space: nowrap
</style>
