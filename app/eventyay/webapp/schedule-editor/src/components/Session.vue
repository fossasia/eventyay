<template lang="pug">
.c-linear-schedule-session(:style="style", @pointerdown.stop="onPointerDown", :class="classes")
	.time-box
		.start(:class="{'has-ampm': startTime?.ampm}", v-if="startTime")
			.clock
				.time {{ startTime.time }}
				.ampm(v-if="startTime.ampm") {{ startTime.ampm }}
			.duration(v-if="durationPretty") {{ durationPretty }}
		.duration(v-else-if="durationPretty") {{ durationPretty }}
	.info
		.title(:class="{'title-clamped': isShortSession}") {{ getLocalizedString(session.title) }}
		.session-type(v-if="sessionType", :title="sessionType") {{ sessionType }}
		.speakers(v-if="hasSpeakersWithNames", :class="{'speakers-clamped': isShortSession}") {{ speakerNames }}
		.pending-line(v-if="session.state === 'pending'")
			i.fa.fa-exclamation-circle
			span {{ $t('Pending proposal state') }}
		.bottom-info(v-if="!isBreak && (session.track || session.do_not_record)")
			.track(v-if="session.track", :title="getLocalizedString(session.track.name)") {{ getLocalizedString(session.track.name) }}
			.do_not_record.no-print(v-if="session.do_not_record", :title="$t('This session will not be recorded.')", :aria-label="$t('This session will not be recorded.')")
				svg(viewBox="0 0 116.59076 116.59076", width="24px", height="24px", fill="none", xmlns="http://www.w3.org/2000/svg", aria-hidden="true")
					g(transform="translate(-9.3465481,-5.441411)")
						rect.camera-body(width="52.753284", height="39.619537", x="35.496307", y="43.927021", rx="5.5179553", ry="7.573648")
						path.camera-lens(d="M 99.787546,47.04792 V 80.425654 L 77.727407,63.736793 Z")
						path.camera-slash(d="m 35.553146,95.825578 64.177559,-64.17757 m 16.294055,32.08879 A 48.382828,48.382828 0 0 1 67.641925,112.11961 48.382828,48.382828 0 0 1 19.259099,63.736798 48.382828,48.382828 0 0 1 67.641925,15.353968 48.382828,48.382828 0 0 1 116.02476,63.736798 Z")
	.warning.no-print(v-if="warnings?.length", tabindex="0", :aria-label="warningTooltipText(warnings)")
		.warning-icon.text-danger
			span(v-if="warnings.length > 1") {{ warnings.length }}
			i.fa.fa-exclamation-triangle(aria-hidden="true")
		.warning-tooltip(role="tooltip")
			p(v-for="warning of warnings") {{ warning.message }}
	button.unschedule-btn.no-print(v-if="showUnschedule", type="button", @pointerdown.stop, @pointerup.stop, @click.stop="onUnschedule", :aria-label="$t('Remove from schedule')", :title="$t('Remove from schedule')")
		i.fa.fa-times(aria-hidden="true")
	.break-hover-frame.no-print(v-if="showBreakHandles", aria-hidden="true")
	.break-stretch-handle.handle-left.no-print(
		v-if="showBreakHandles",
		role="separator",
		aria-orientation="vertical",
		tabindex="0",
		:aria-label="$t('Extend or shrink break to the left room')",
		@pointerdown.stop.prevent="onStretchPointerDown('left', $event)",
		@click.stop="",
		@keydown.stop="onStretchKeydown('left', $event)"
	)
		svg.break-corner-arc(v-for="corner in STRETCH_CORNERS", :key="corner", :class="corner", viewBox="0 0 12 12", width="12", height="12", aria-hidden="true")
			path.arc-outline(:d="CORNER_ARC_PATH")
			path.arc-fill(:d="CORNER_ARC_PATH")
		span.break-stretch-indicator(aria-hidden="true")
	.break-stretch-handle.handle-right.no-print(
		v-if="showBreakHandles",
		role="separator",
		aria-orientation="vertical",
		tabindex="0",
		:aria-label="$t('Extend or shrink break to the right room')",
		@pointerdown.stop.prevent="onStretchPointerDown('right', $event)",
		@click.stop="",
		@keydown.stop="onStretchKeydown('right', $event)"
	)
		svg.break-corner-arc(v-for="corner in STRETCH_CORNERS", :key="corner", :class="corner", viewBox="0 0 12 12", width="12", height="12", aria-hidden="true")
			path.arc-outline(:d="CORNER_ARC_PATH")
			path.arc-fill(:d="CORNER_ARC_PATH")
		span.break-stretch-indicator(aria-hidden="true")
	.break-stretch-handle.handle-bottom.no-print(
		v-if="showBreakHandles",
		role="separator",
		aria-orientation="horizontal",
		tabindex="0",
		:aria-label="$t('Extend or shrink break duration')",
		@pointerdown.stop.prevent="onStretchPointerDown('bottom', $event)",
		@click.stop="",
		@keydown.stop="onStretchKeydown('bottom', $event)"
	)
		span.break-stretch-indicator(aria-hidden="true")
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
  overrideEnd?: Moment | null
  allowUnschedule?: boolean
}>()

const emit = defineEmits<{
  (e: 'startDragging', payload: { session: Session; event: PointerEvent }): void
  (e: 'editSession', payload: Session): void
  (e: 'deleteSession', payload: Session): void
  (e: 'unscheduleSession', payload: Session): void
  (e: 'startStretch', payload: { session: Session; edge: 'left' | 'right' | 'bottom'; event: PointerEvent }): void
  (e: 'stepStretch', payload: { session: Session; edge: 'left' | 'right' | 'bottom'; delta: -1 | 1 }): void
}>()

const STRETCH_CORNERS = ['corner-top', 'corner-bottom'] as const
const CORNER_ARC_PATH = 'M 2 8.5 L 2 8 A 6 6 0 0 1 8 2 L 8.5 2'

const mode = resolveMode()
const isBreak = computed(() => resolveSessionKind(mode, props.session) === 'break')
const showUnschedule = computed(() => Boolean(props.allowUnschedule && !isBreak.value && !props.isDragClone && props.session.code))
const showBreakHandles = computed(() =>
  Boolean(
    isBreak.value &&
    !props.isDragClone &&
    props.session.room &&
    !String(props.session.id).startsWith('temp-') &&
    Number(props.session.id) >= 0
  )
)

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

const startTime = computed<{ time: string; ampm?: string } | undefined>(() => {
  const time: Moment | undefined = props.overrideStart || props.session.start
  if (!time) return undefined

  if (moment.localeData().longDateFormat('LT').endsWith(' A')) {
    return {
      time: time.format('h:mm'),
      ampm: time.format('A'),
    }
  } else {
    return { time: time.format('LT') }
  }
})

const durationMinutes = computed<number>(() => {
  if (props.overrideStart && props.overrideEnd) {
    return moment(props.overrideEnd).diff(props.overrideStart, 'minutes')
  }
  if (!props.session.start || !props.session.end) return props.session.duration
  return moment(props.session.end).diff(props.session.start, 'minutes')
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
    return `${minutes}${minLabel}`
  }
  const hours = Math.floor(minutes / 60)
  const leftoverMinutes = minutes % 60
  if (leftoverMinutes) {
    return `${hours}${hourLabel}${leftoverMinutes}${minLabel}`
  }
  return `${hours}${hourLabel}`
})

function releaseCaptureIfHeld(el: HTMLElement | null, pointerId: number): void {
  if (el?.releasePointerCapture && el.hasPointerCapture?.(pointerId)) {
    try {
      el.releasePointerCapture(pointerId)
    } catch (error) {
      console.warn('Failed to release pointer capture', { pointerId, error })
    }
  }
}

function onPointerDown(event: PointerEvent): void {
  if (!event.isPrimary || event.button !== 0) return
  releaseCaptureIfHeld(event.target as HTMLElement | null, event.pointerId)
  emit('startDragging', { session: props.session, event })
}

function onUnschedule(): void {
  emit('unscheduleSession', props.session)
}

function onStretchPointerDown(edge: 'left' | 'right' | 'bottom', event: PointerEvent): void {
  if (!event.isPrimary || event.button !== 0) return
  releaseCaptureIfHeld(event.target as HTMLElement | null, event.pointerId)
  emit('startStretch', { session: props.session, edge, event })
}

function onStretchKeydown(edge: 'left' | 'right' | 'bottom', event: KeyboardEvent): void {
  if (edge === 'bottom') {
    if (event.key === 'ArrowUp' || event.key === 'ArrowDown') {
      event.preventDefault()
      emit('stepStretch', { session: props.session, edge, delta: event.key === 'ArrowUp' ? -1 : 1 })
    }
    return
  }
  if (event.key === 'ArrowLeft' || event.key === 'ArrowRight') {
    event.preventDefault()
    emit('stepStretch', { session: props.session, edge, delta: event.key === 'ArrowLeft' ? -1 : 1 })
  }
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

stretchHandleActive(borderAlpha)
	.break-stretch-indicator
		background-color: #e5e7eb
		border-color: rgba(0, 0, 0, borderAlpha)
		box-shadow: 0 1px 3px rgba(0, 0, 0, 0.14)
	.break-corner-arc
		.arc-outline
			stroke: rgba(0, 0, 0, borderAlpha)
		.arc-fill
			stroke: #e5e7eb

.c-linear-schedule-session
	display: flex
	min-width: 300px
	min-height: 96px
	margin: 8px
	overflow: hidden
	color: $clr-primary-text-light
	position: relative
	cursor: pointer
	touch-action: none
	@media (max-width: 767px)
		min-width: 250px
	&.clone
		z-index: 200
	&.dragging
		opacity: 0.3
		cursor: inherit
	.break-hover-frame
		position: absolute
		inset: 0
		border: 1px solid rgba(0, 0, 0, 0.1)
		border-radius: 6px
		pointer-events: none
		z-index: 9
		opacity: 0
		transition: opacity 0.15s ease
	.break-stretch-handle
		position: absolute
		top: -2px
		bottom: -2px
		width: 14px
		box-sizing: border-box
		padding: 0
		margin: 0
		cursor: ew-resize
		touch-action: none
		z-index: 10
		opacity: 0
		transition: opacity 0.15s ease
		&::before
			content: ''
			position: absolute
			inset: -4px
			cursor: ew-resize
		.break-stretch-indicator
			position: absolute
			top: 50%
			width: 3.5px
			height: 14px
			box-sizing: border-box
			border-radius: 999px
			background-color: rgba(248, 250, 252, 0.94)
			border: 1px solid rgba(0, 0, 0, 0.15)
			box-shadow: 0 1px 2px rgba(0, 0, 0, 0.06)
			pointer-events: none
			transform: translateY(-50%) scaleY(0.85)
			transition: transform 0.15s ease, background-color 0.15s ease, border-color 0.15s ease, box-shadow 0.15s ease
		.break-corner-arc
			position: absolute
			width: 12px
			height: 12px
			pointer-events: none
			overflow: visible
			.arc-outline
				fill: none
				stroke: rgba(0, 0, 0, 0.15)
				stroke-width: 3.4
				stroke-linecap: round
				transition: stroke 0.15s ease
			.arc-fill
				fill: none
				stroke: rgba(248, 250, 252, 0.94)
				stroke-width: 1.8
				stroke-linecap: round
				transition: stroke 0.15s ease
		&.handle-left
			left: -2px
			.break-stretch-indicator
				left: 0.25px
			.break-corner-arc.corner-top
				top: 0
				left: 0
			.break-corner-arc.corner-bottom
				bottom: 0
				left: 0
				transform: scaleY(-1)
		&.handle-right
			right: -2px
			.break-stretch-indicator
				right: 0.25px
			.break-corner-arc.corner-top
				top: 0
				right: 0
				transform: scaleX(-1)
			.break-corner-arc.corner-bottom
				bottom: 0
				right: 0
				transform: scale(-1)
		&.handle-bottom
			top: auto
			bottom: -3px
			left: 12px
			right: 12px
			width: auto
			height: 7px
			cursor: ns-resize
			&::before
				inset: 0 0 -4px 0
				cursor: ns-resize
			.break-stretch-indicator
				top: auto
				bottom: 0.25px
				left: 50%
				width: 14px
				height: 3.5px
				transform: translateX(-50%) scaleX(0.85)
			&:hover,
			&:focus-visible
				.break-stretch-indicator
					transform: translateX(-50%) scaleX(1.08)
		&:hover,
		&:focus-visible
			stretchHandleActive(0.34)
			.break-stretch-indicator
				transform: translateY(-50%) scaleY(1.08)
		&:focus-visible
			outline: 2px solid rgba(55, 65, 81, 0.6)
			outline-offset: 0
			border-radius: 6px
	&.isbreak
		background-color: $clr-grey-200
		border-radius: 6px
		&:hover:not(.dragging):not(.clone),
		&:focus-within:not(.dragging):not(.clone)
			overflow: visible
			.break-hover-frame
				opacity: 1
			.break-stretch-handle
				opacity: 1
				.break-stretch-indicator
					transform: translateY(-50%) scaleY(1)
				&.handle-bottom .break-stretch-indicator
					transform: translateX(-50%) scaleX(1)
		.time-box
			background-color: $clr-grey-500
			.start
				color: $clr-primary-text-dark
			.duration
				color: $clr-secondary-text-dark
		.info
			justify-content: center
			align-items: center
			.title
				font-size: 20px
				color: $clr-secondary-text-light
				align: center
	&.istalk
		.time-box
			background-color: var(--track-color)
			.start
				color: $clr-primary-text-dark
		.info
			border: 1px solid $clr-dividers-light
			border-left: none
			border-radius: 0 6px 6px 0
			background-color: $clr-white
			.title
				font-size: 16px
				margin-bottom: 4px
		&:hover
			.info
				border: 1px solid var(--track-color)
				border-left: none
				.title
					color: var(--color-primary)
	&.pending, &.unconfirmed
		.time-box
			opacity: 0.5
		.info
			background-image: repeating-linear-gradient(-38deg, $clr-grey-100, $clr-grey-100 10px, $clr-white 10px, $clr-white 20px)
		&:hover
			.info
				border: 1px solid var(--track-color)
				border-left: none
				.title
					color: var(--color-primary)
	&.pending
		.info
			border-style: dashed dashed dashed none
	.time-box
		width: 64px
		flex-shrink: 0
		box-sizing: border-box
		padding: 10px 4px 6px 4px
		border-radius: 6px 0 0 6px
		display: flex
		flex-direction: column
		align-items: center
		&:not(:has(.start))
			justify-content: center
		.start
			color: $clr-primary-text-dark
			display: flex
			flex-direction: column
			align-items: center
			text-align: center
			width: 100%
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
				font-weight: 400
				font-size: 10px
				margin-top: 1px
				opacity: 0.85
				text-transform: uppercase
				white-space: nowrap
			.duration
				font-weight: 400
				font-size: 11px
				color: rgba(255, 255, 255, 0.7)
				margin-top: 4px
				white-space: nowrap
		> .duration
			font-weight: 500
			font-size: 13px
			color: $clr-primary-text-dark
			white-space: nowrap
	.info
		flex: auto
		display: flex
		flex-direction: column
		padding: 8px
		min-width: 0
		.title
			font-weight: 500
			&.title-clamped
				sessionTextClamp(2)
		.session-type
			font-size: 11px
			font-weight: 600
			text-transform: uppercase
			letter-spacing: 0.04em
			color: $clr-secondary-text-light
			margin-bottom: 2px
			display: block
			min-width: 0
			max-width: 100%
			line-height: 1.2
			ellipsis()
		.speakers
			color: $clr-secondary-text-light
			&.speakers-clamped
				sessionTextClamp(1)
		.bottom-info
			flex: auto
			display: flex
			align-items: flex-end
			gap: 6px
			min-width: 0
			.track
				flex: 1 1 auto
				min-width: 0
				color: var(--track-color)
				font-size: 11px
				line-height: 1.2
				ellipsis()
		.do_not_record
			flex: none
			display: flex
			align-items: center
			line-height: 0
			.camera-body, .camera-lens
				fill: #000000
				stroke: none
			.camera-slash
				fill: none
				stroke: #b23e65
				stroke-width: 12
				stroke-linecap: round
	.pending-line
		color: $clr-warning
		.fa
			margin-right: 4px
	.warning
		position: absolute
		top: 0
		right: 0
		z-index: 3
		padding: 4px
		margin: 4px
		color: #b23e65
		font-size: 16px
		outline: none
		&:focus-visible
			outline: 2px solid var(--color-primary)
			outline-offset: 1px
			border-radius: 4px
		.warning-icon
			display: flex
			align-items: center
			span
				padding-right: 4px
		.warning-tooltip
			display: none
			position: absolute
			top: calc(100% + 4px)
			right: 0
			width: max-content
			max-width: 240px
			padding: 8px 10px
			background-color: #1e293b
			color: #fff
			font-size: 12px
			font-weight: 500
			line-height: 1.35
			text-align: left
			white-space: normal
			border-radius: 6px
			box-shadow: 0 8px 20px rgba(0, 0, 0, 0.18)
			pointer-events: none
			p
				margin: 0
				& + p
					margin-top: 4px
		&:hover .warning-tooltip,
		&:focus-visible .warning-tooltip
			display: block
	&:has(.unschedule-btn)
		.info
			padding-right: 26px
		.warning
			right: 28px
	.unschedule-btn
		position: absolute
		top: 4px
		right: 4px
		z-index: 2
		display: flex
		align-items: center
		justify-content: center
		width: 22px
		height: 22px
		padding: 0
		border: none
		border-radius: 4px
		background-color: $clr-white
		color: $clr-secondary-text-light
		cursor: pointer
		.fa
			font-size: 14px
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
		.time-box
			border-radius: 0 6px 6px 0
		&.isbreak
			.time-box
				border-radius: 0 6px 6px 0
		&.istalk
			.info
				border-left: 1px solid $clr-dividers-light
				border-right: none
				border-radius: 6px 0 0 6px
			&:hover .info
				border-left: 1px solid var(--track-color)
				border-right: none
		&.pending, &.unconfirmed
			.info
				border-left: 1px solid $clr-dividers-light
				border-right: none
				border-radius: 6px 0 0 6px
			&:hover .info
				border-left: 1px solid var(--track-color)
				border-right: none
		&.pending .info
			border-style: dashed none dashed dashed
		&.is-drop-target .info
			border-style: dashed none dashed dashed
		.warning
			right: auto
			left: 0
			.warning-tooltip
				right: auto
				left: 0
		&:has(.unschedule-btn)
			.info
				padding-right: 8px
				padding-left: 26px
			.warning
				right: auto
				left: 28px
		.unschedule-btn
			right: auto
			left: 4px

@media print
	.c-linear-schedule-session .unschedule-btn,
	.c-linear-schedule-session .break-hover-frame,
	.c-linear-schedule-session .break-stretch-handle,
	.c-linear-schedule-session .warning-tooltip
		display: none
	.c-linear-schedule-session.isbreak
		border: 2px solid $clr-grey-300
	.c-linear-schedule-session.istalk .time-box
		border: 2px solid var(--track-color)
	.c-linear-schedule-session.istalk .info
		border-right: 2px solid var(--track-color)
		border-top: 2px solid var(--track-color)
		border-bottom: 2px solid var(--track-color)
</style>
