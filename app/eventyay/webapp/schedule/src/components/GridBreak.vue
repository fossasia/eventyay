<template lang="pug">
.c-grid-schedule-break(:class="{ 'short-break': isShortBreak }", :style="style")
	.time-box
		.start(:class="{ 'has-ampm': hasAmPm }")
			.clock
				.time {{ hasAmPm ? session.start.clone().tz(timezone).format('h:mm') : session.start.clone().tz(timezone).format('HH:mm') }}
				.ampm(v-if="hasAmPm") {{ session.start.clone().tz(timezone).format('A') }}
			.duration {{ getPrettyDuration(session.start, session.end) }}
		.buffer
	.info
		.title {{ getLocalizedString(session.title) }}
</template>
<script>
import { getLocalizedString, getPrettyDuration } from '../utils'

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
		isShortBreak () {
			if (!this.session?.start || !this.session?.end?.diff) return false
			const minutes = Math.round(this.session.end.diff(this.session.start, 'minutes', true))
			return minutes > 0 && minutes <= 15
		},
	},
	methods: {
		getLocalizedString,
		getPrettyDuration,
	},
}
</script>
<style lang="stylus">
// Grid breaks are plain divs, not Session.vue instances. Keep card layout here so
// styles always ship with the grid chunk (same pattern as schedule-editor isbreak).
.c-grid-schedule-break
	z-index: 10
	display: flex
	align-items: stretch
	min-height: 80px
	overflow: hidden
	color: rgb(13 15 16)
	position: relative
	font-size: 14px
	border-radius: 6px
	background-color: $clr-grey-200
	.time-box
		width: 64px
		flex-shrink: 0
		box-sizing: border-box
		padding: 10px 4px 6px
		border-radius: 6px 0 0 6px
		display: flex
		flex-direction: column
		align-items: center
		background-color: $clr-grey-500
		.start
			display: flex
			flex-direction: column
			align-items: center
			text-align: center
			width: 100%
			color: $clr-primary-text-dark
			&.has-ampm
				align-self: stretch
			.clock
				display: flex
				flex-direction: column
				align-items: center
				max-width: 100%
			.time
				font-size: 14px
				font-weight: 700
				line-height: 1.2
				white-space: nowrap
				font-variant-numeric: tabular-nums
			.ampm
				font-size: 10px
				margin-top: 1px
				opacity: 0.85
				text-transform: uppercase
				white-space: nowrap
		.duration
			font-size: 11px
			margin-top: 4px
			color: $clr-secondary-text-dark
			white-space: nowrap
		.buffer
			flex: auto
	.info
		flex: auto
		display: flex
		flex-direction: column
		padding: 8px
		min-width: 0
		border-radius: 0 6px 6px 0
		background-color: $clr-grey-200
		border: none
		justify-content: center
		align-items: center
		.title
			font-size: 16px
			font-weight: 500
			color: $clr-secondary-text-light
			text-align: center
</style>
