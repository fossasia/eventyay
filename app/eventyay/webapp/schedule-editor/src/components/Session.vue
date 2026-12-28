<template lang="pug">
.c-linear-schedule-session(:style="style", @pointerdown.stop="onPointerDown", :class="classes")
	template(v-if="isBreak")
		.break-content
			span.time-range(v-if="timeRangeLabel") {{ timeRangeLabel }}
			span.separator(v-if="timeRangeLabel", aria-hidden="true") ·
			span.title {{ getLocalizedString(session.title) }}
			span.duration-chip(v-if="durationPretty") {{ durationPretty }}
		button.unschedule-btn.no-print(v-if="showUnschedule", type="button", @pointerdown.stop, @pointerup.stop, @click.stop="onUnschedule", :aria-label="$t('Remove from schedule')", :title="$t('Remove from schedule')")
			i.fa.fa-times(aria-hidden="true")
	template(v-else)
		.session-card-body
			.session-top-row
				.time-box
					span.time-range(v-if="timeRangeLabel") {{ timeRangeLabel }}
					span.duration-chip(v-if="durationPretty") {{ durationPretty }}
				.session-top-actions.no-print(v-if="warnings?.length || showUnschedule")
					.warning(v-if="warnings?.length", tabindex="0", :aria-label="warningTooltipText(warnings)")
						.warning-chip
							svg.warning-svg(viewBox="0 0 24 24", width="12", height="12", fill="none", stroke="currentColor", stroke-width="2.4", stroke-linecap="round", stroke-linejoin="round", aria-hidden="true")
								path(d="M10.29 3.86L1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z")
								line(x1="12", y1="9", x2="12", y2="13")
								line(x1="12", y1="17", x2="12.01", y2="17")
							span.warning-count {{ warnings.length }}
						.warning-tooltip(role="tooltip")
							p(v-for="warning of warnings")
								span.warning-dot(aria-hidden="true") •
								span {{ warning.message }}
					button.unschedule-btn(v-if="showUnschedule", type="button", @pointerdown.stop, @pointerup.stop, @click.stop="onUnschedule", :aria-label="$t('Remove from schedule')", :title="$t('Remove from schedule')")
						i.fa.fa-times(aria-hidden="true")
			.info
				.title(:class="{'title-clamped': isShortSession}") {{ getLocalizedString(session.title) }}
				.meta-row(v-if="sessionType || isPending || isUnconfirmed")
					.session-type(v-if="sessionType", :title="sessionType") {{ sessionType }}
					span.status-pill.pending-pill(v-if="isPending", :title="$t('Pending proposal state')") {{ $t('Pending') }}
					span.status-pill.unconfirmed-pill(v-else-if="isUnconfirmed") {{ $t('Unconfirmed') }}
				.speakers(v-if="hasSpeakersWithNames", :class="{'speakers-clamped': isShortSession}") {{ speakerNames }}
				.bottom-info(v-if="session.track || session.do_not_record")
					.track(v-if="session.track", :title="getLocalizedString(session.track.name)") {{ getLocalizedString(session.track.name) }}
					.do_not_record.no-print(v-if="session.do_not_record", :title="$t('This session will not be recorded.')", :aria-label="$t('This session will not be recorded.')")
						svg(viewBox="0 0 116.59076 116.59076", width="18px", height="18px", fill="none", xmlns="http://www.w3.org/2000/svg", aria-hidden="true")
							g(transform="translate(-9.3465481,-5.441411)")
								rect.camera-body(width="52.753284", height="39.619537", x="35.496307", y="43.927021", rx="5.5179553", ry="7.573648")
								path.camera-lens(d="M 99.787546,47.04792 V 80.425654 L 77.727407,63.736793 Z")
								path.camera-slash(d="m 35.553146,95.825578 64.177559,-64.17757 m 16.294055,32.08879 A 48.382828,48.382828 0 0 1 67.641925,112.11961 48.382828,48.382828 0 0 1 19.259099,63.736798 48.382828,48.382828 0 0 1 67.641925,15.353968 48.382828,48.382828 0 0 1 116.02476,63.736798 Z")
</template>

<script lang="ts" setup>
import { computed } from 'vue'
import moment, { Moment } from 'moment-timezone'
import { translate } from '~/lib/i18n'
import { getLocalizedString, warningTooltipText } from '~/utils'
import { resolveMode, resolveSessionKind } from '~/teamshifts-adapter'

interface Speaker {
  name: string
  code?: string
  [key: string]: string | undefined
}

interface Track {
  name: string | Record<string, string>
  color?: string
  id?: number | string
  [key: string]: string | number | Record<string, string> | undefined
}

interface Session {
  id: number | string
  title: string | Record<string, string>
  speakers?: Speaker[]
  state?: string
  track?: Track
  start?: Moment
  end?: Moment
  code?: string | null
  duration: number
  abstract?: string
  room?: string | number
  do_not_record?: boolean
  session_type?: string | Record<string, string>
  submission_type?: string | Record<string, string>
  [key: string]: string | number | boolean | Record<string, string> | Speaker[] | Track | Moment | null | undefined
}

interface Warning {
  message: string
  type?: string
  [key: string]: string | undefined
}

const props = defineProps<{
  session: Session
  warnings?: Warning[]
  isDragged?: boolean
  isDragClone?: boolean
  overrideStart?: Moment | null
  allowUnschedule?: boolean
}>()

const emit = defineEmits<{
  (e: 'startDragging', payload: { session: Session; event: PointerEvent }): void
  (e: 'editSession', payload: Session): void
  (e: 'deleteSession', payload: Session): void
  (e: 'unscheduleSession', payload: Session): void
}>()

const mode = resolveMode()
const isBreak = computed(() => resolveSessionKind(mode, props.session) === 'break')
const showUnschedule = computed(() => Boolean(props.allowUnschedule && !isBreak.value && !props.isDragClone && props.session.code))

const sessionType = computed<string>(() => {
  if (isBreak.value) return ''
  const st = props.session.session_type || props.session.submission_type
  if (!st) return ''
  if (typeof st === 'string') return st
  return getLocalizedString(st) || ''
})

const hasSpeakersWithNames = computed(() => {
  return props.session.speakers && props.session.speakers.some(speaker => speaker.name)
})

const speakerNames = computed(() => {
  if (!props.session.speakers) return ''
  return props.session.speakers
    .filter(speaker => speaker.name)
    .map(speaker => speaker.name)
    .join(', ')
})

const classes = computed(() => {
  const cls: string[] = []

  if (isBreak.value) {
    cls.push('isbreak')
  } else {
    cls.push('istalk')

    if (props.session.state === 'pending') {
      cls.push('pending')
    } else if (
      props.session.state &&
      props.session.state !== 'confirmed' &&
      props.session.state !== 'accepted'
    ) {
      cls.push('unconfirmed')
    } else if (props.session.state !== 'confirmed') {
      cls.push('unconfirmed')
    }
  }

  if (props.isDragged) cls.push('dragging')
  if (props.isDragClone) cls.push('clone')
  if (isShortSession.value) cls.push('short-session')

  return cls
})

const style = computed(() => {
  const trackColor = props.session.track?.color || 'var(--color-primary)'
  return { '--track-color': trackColor }
})

const isPending = computed(() => !isBreak.value && props.session.state === 'pending')
const isUnconfirmed = computed(() => {
  if (isBreak.value || isPending.value) return false
  return props.session.state !== 'confirmed'
})

const formatMomentTime = (time?: Moment): { time: string; ampm?: string } | undefined => {
  if (!time) return undefined
  if (moment.localeData().longDateFormat('LT').endsWith(' A')) {
    return {
      time: time.format('h:mm'),
      ampm: time.format('A'),
    }
  }
  return { time: time.format('LT') }
}

const startTime = computed<{ time: string; ampm?: string } | undefined>(() => {
  const time: Moment | undefined = props.overrideStart || props.session.start
  return formatMomentTime(time)
})

const durationMinutes = computed<number>(() => {
  if (!props.session.start || !props.session.end) return props.session.duration
  return moment(props.session.end).diff(props.session.start, 'minutes')
})

const endTime = computed<{ time: string; ampm?: string } | undefined>(() => {
  const baseStart: Moment | undefined = props.overrideStart || props.session.start
  if (!baseStart) return undefined
  const computedEnd = props.overrideStart
    ? props.overrideStart.clone().add(durationMinutes.value, 'minutes')
    : props.session.end
  return formatMomentTime(computedEnd)
})

const timeRangeLabel = computed<string>(() => {
  const start = startTime.value
  const end = endTime.value
  if (!start) return ''
  if (!end) return start.ampm ? `${start.time} ${start.ampm}` : start.time
  if (start.ampm && end.ampm) {
    return start.ampm === end.ampm
      ? `${start.time} – ${end.time} ${end.ampm}`
      : `${start.time} ${start.ampm} – ${end.time} ${end.ampm}`
  }
  return `${start.time} – ${end.time}`
})

const isShortSession = computed<boolean>(() => {
  const minutes = durationMinutes.value
  return minutes > 0 && minutes <= 15
})

const durationPretty = computed<string | undefined>(() => {
  const minutes = durationMinutes.value
  if (!minutes) return undefined
  const minLabel = translate('min')
  const hourLabel = translate('h')

  if (minutes <= 60) {
    return `${minutes} ${minLabel}`
  }
  const hours = Math.floor(minutes / 60)
  const leftoverMinutes = minutes % 60
  if (leftoverMinutes) {
    return `${hours} ${hourLabel} ${leftoverMinutes} ${minLabel}`
  }
  return `${hours} ${hourLabel}`
})

function onPointerDown(event: PointerEvent): void {
  if (!event.isPrimary || event.button !== 0) return
  const el = event.target as HTMLElement
  if (el && el.releasePointerCapture) {
    try {
      el.releasePointerCapture(event.pointerId)
    } catch {
      // ignore pointer capture release failure
    }
  }
  emit('startDragging', { session: props.session, event })
}

function onUnschedule(): void {
  emit('unscheduleSession', props.session)
}
</script>

<style lang="stylus">
sessionTextClamp(lines)
	min-width: 0
	min-height: 0
	display: -webkit-box
	-webkit-line-clamp: lines
	line-clamp: lines
	-webkit-box-orient: vertical
	overflow: hidden
	overflow-wrap: break-word
	overflow-wrap: anywhere
	word-break: break-word
	text-overflow: ellipsis

sessionTextExpand()
	display: block
	-webkit-line-clamp: unset
	line-clamp: unset
	-webkit-box-orient: unset
	overflow: hidden
	white-space: normal
	overflow-wrap: break-word
	overflow-wrap: anywhere
	word-break: break-word
	text-overflow: clip

.c-linear-schedule-session
	display: flex
	align-items: stretch
	min-width: 248px
	min-height: 76px
	margin: 4px
	overflow: hidden
	color: $clr-primary-text-light
	position: relative
	cursor: pointer
	touch-action: none
	background-color: $clr-white
	border: 1px solid $clr-dividers-light
	border-left: 4px solid var(--track-color)
	border-radius: 6px
	box-sizing: border-box
	&.clone
		z-index: 200
	&.dragging
		opacity: 0.35
		cursor: inherit
	&.isbreak
		min-height: 44px
		align-items: center
		justify-content: center
		border-left-color: $clr-grey-500
		background-color: $clr-white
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
				font-size: 12px
				font-weight: 500
				white-space: nowrap
				font-variant-numeric: tabular-nums
				color: $clr-primary-text-light
			.separator
				color: $clr-secondary-text-light
			.title
				font-size: 13px
				font-weight: 500
				color: $clr-secondary-text-light
			.duration-chip
				display: inline-flex
				align-items: center
				padding: 2px 7px
				border-radius: 999px
				background-color: $clr-grey-100
				color: $clr-secondary-text-light
				font-size: 10px
				font-weight: 500
				line-height: 1.2
				white-space: nowrap
	&.istalk
		&:hover
			border-color: var(--track-color)
			.info .title
				color: var(--color-primary)
	&.pending, &.unconfirmed
		background-image: repeating-linear-gradient(-38deg, $clr-grey-100, $clr-grey-100 10px, $clr-white 10px, $clr-white 20px)
		&:hover
			border-color: var(--track-color)
			.info .title
				color: var(--color-primary)
	&.pending
		border-style: dashed dashed dashed solid
	.session-card-body
		flex: 1 1 auto
		min-width: 0
		display: flex
		flex-direction: column
		padding: 6px 10px 8px 10px
		gap: 3px
	.session-top-row
		display: flex
		align-items: center
		justify-content: space-between
		gap: 6px
		flex-wrap: nowrap
		min-width: 0
	.time-box
		display: flex
		align-items: center
		gap: 6px
		min-width: 0
		flex: 1 1 auto
		.time-range
			display: inline-flex
			align-items: center
			height: 20px
			font-size: 12px
			font-weight: 500
			line-height: 1
			letter-spacing: -0.01em
			white-space: nowrap
			font-variant-numeric: tabular-nums
			color: $clr-primary-text-light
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
			flex-shrink: 0
	.session-top-actions
		display: inline-flex
		align-items: center
		gap: 4px
		flex-shrink: 0
	.info
		flex: 1 1 auto
		display: flex
		flex-direction: column
		gap: 2px
		min-width: 0
		.title
			font-size: 14px
			font-weight: 600
			line-height: 1.3
			&.title-clamped
				sessionTextClamp(2)
		.meta-row
			display: flex
			align-items: center
			gap: 6px
			flex-wrap: wrap
			min-width: 0
		.session-type
			font-size: 10px
			font-weight: 600
			text-transform: uppercase
			letter-spacing: 0.04em
			color: $clr-secondary-text-light
			display: block
			min-width: 0
			max-width: 100%
			line-height: 1.2
			ellipsis()
		.status-pill
			display: inline-flex
			align-items: center
			padding: 1px 6px
			border-radius: 4px
			font-size: 9px
			font-weight: 600
			text-transform: uppercase
			letter-spacing: 0.03em
			line-height: 1.2
			white-space: nowrap
			background-color: rgba(255, 152, 0, 0.14)
			color: #b26a00
			border: 1px solid rgba(255, 152, 0, 0.35)
		.speakers
			font-size: 12px
			color: $clr-secondary-text-light
			&.speakers-clamped
				sessionTextClamp(1)
		.bottom-info
			margin-top: auto
			flex: 0 0 auto
			display: flex
			align-items: center
			justify-content: space-between
			gap: 6px
			min-width: 0
			min-height: 20px
			padding-top: 4px
			.track
				flex: 0 1 auto
				min-width: 0
				color: var(--track-color)
				font-size: 11px
				font-weight: 500
				line-height: 20px
				height: 20px
				ellipsis()
		.do_not_record
			flex: none
			display: flex
			align-items: center
			line-height: 0
			margin-inline-start: auto
			.camera-body, .camera-lens
				fill: #000000
				stroke: none
			.camera-slash
				fill: none
				stroke: #b23e65
				stroke-width: 12
				stroke-linecap: round
	.warning
		position: relative
		z-index: 3
		color: #b23e65
		outline: none
		cursor: help
		&:focus-visible
			outline: 2px solid var(--color-primary)
			outline-offset: 1px
			border-radius: 999px
		.warning-chip
			display: inline-flex
			align-items: center
			gap: 3px
			padding: 2px 6px
			border-radius: 999px
			font-size: 11px
			font-weight: 600
			line-height: 1
			color: #b23e65
			background-color: rgba(178, 62, 101, 0.10)
			border: 1px solid rgba(178, 62, 101, 0.32)
			white-space: nowrap
		.warning-svg
			flex-shrink: 0
		.warning-tooltip
			display: none
			position: absolute
			top: calc(100% + 6px)
			right: 0
			width: max-content
			max-width: 240px
			padding: 8px 10px
			background-color: $clr-white
			color: #334155
			border: 1px solid #e2e8f0
			font-size: 12px
			font-weight: 500
			line-height: 1.35
			text-align: left
			white-space: normal
			border-radius: 6px
			box-shadow: 0 8px 20px rgba(0, 0, 0, 0.12)
			pointer-events: none
			z-index: 50
			p
				margin: 0
				display: flex
				align-items: flex-start
				gap: 6px
				& + p
					margin-top: 4px
			.warning-dot
				color: #b23e65
				font-weight: 700
		&:hover .warning-tooltip,
		&:focus-visible .warning-tooltip
			display: block
	.unschedule-btn
		display: inline-flex
		align-items: center
		justify-content: center
		width: 26px
		height: 26px
		padding: 0
		border: none
		border-radius: 4px
		background-color: transparent
		color: $clr-secondary-text-light
		cursor: pointer
		flex-shrink: 0
		.fa
			font-size: 13px
			pointer-events: none
		&:hover, &:focus-visible
			color: #b23e65
			background-color: $clr-grey-100
		&:focus-visible
			outline: 2px solid var(--color-primary)
			outline-offset: 1px

	&.short-session
		overflow: hidden
		.info
			overflow: hidden
			min-height: 0
	@media (hover: hover) and (pointer: fine)
		&:hover:not(.dragging, .clone)
			overflow: visible
			z-index: 12
			.title.title-clamped, .speakers.speakers-clamped
				sessionTextExpand()
	&:focus-within:not(.dragging, .clone)
		overflow: visible
		z-index: 12

html[dir="rtl"],
html.rtl
	.c-linear-schedule-session
		border-left: 1px solid $clr-dividers-light
		border-right: 4px solid var(--track-color)
		&.isbreak
			border-right-color: $clr-grey-500
		&.pending
			border-style: dashed solid dashed dashed
		.warning .warning-tooltip
			right: auto
			left: 0

@media print
	.c-linear-schedule-session .unschedule-btn,
	.c-linear-schedule-session .warning-tooltip
		display: none
	.c-linear-schedule-session.isbreak
		border: 2px solid $clr-grey-300
	.c-linear-schedule-session.istalk
		border: 2px solid var(--track-color)
		border-left-width: 4px
</style>
