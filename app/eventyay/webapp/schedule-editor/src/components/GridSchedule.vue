<template lang="pug">
.c-grid-schedule(ref="rootEl", :class="['density-' + density, timeDensityMinutes <= 10 ? 'fine-steps' : '']")
	.grid(ref="grid", :style="gridStyle", :class="gridClasses", @click="onGridClick($event)", @pointerup="stopDragging($event)")
		template(v-for="slice of visibleTimeslices", :key="slice.name")
			.timeslice(:ref="setTimesliceRef", :class="[slice.classes, { 'sub-slice': !slice.isStepAligned }]", :data-slice="slice.iso", :data-name="slice.name", :style="slice.style", @click="slice.isStepAligned && expandTimeslice(slice)")
				span.timeslice-label(v-if="slice.isStepAligned") {{ slice.label }}
				svg(viewBox="0 0 10 10", v-if="slice.isStepAligned && slice.classes && slice.classes.expandable").expand
					path(d="M 0 4 L 5 0 L 10 4 z")
					path(d="M 0 6 L 5 10 L 10 6 z")
			.timeseparator(v-if="slice.isStepAligned", :class="slice.classes", :style="slice.separatorStyle")
		.room(:style="cornerRoomStyle")
		.room(v-for="room of visibleRooms", :key="room.id", :style="roomHeaderStyles.get(String(room.id))")
			span.room-name(:title="getLocalizedString(room.name)") {{ getLocalizedString(room.name) }}
			.hide-room.no-print(v-if="visibleRooms.length > 1", @click="hiddenRooms = rooms.filter(r => hiddenRooms.includes(r) || r === room)")
				i.fa.fa-eye-slash
		.placing-preview-slot(v-show="draggedSession && hoverSlice", :style="previewStyle")
			session.placing-preview(
				v-if="draggedSession",
				:session="draggedSession",
				:isDragClone="true",
				:overrideStart="hoverSlice ? hoverSlice.time : null"
			)
		template(v-for="session of breakGrouping.renderedSessions", :key="session.id")
			session(
				v-if="hasValidPosition(session)"
				:session="session",
				:canEdit="canEdit",
				:canStretch="canStretch && !allowOverlap",
				:isStretching="Boolean(stretchingBreak && String(stretchingBreak.session.id) === String(session.id))",
				:isStretchingDuration="Boolean(stretchingBreak && stretchingBreak.direction === 'bottom' && String(stretchingBreak.session.id) === String(session.id))",
				:overrideEnd="stretchingBreak && stretchingBreak.direction === 'bottom' && String(stretchingBreak.session.id) === String(session.id) ? stretchTargetEnd : null",
				:warnings="warningsFor(session)",
				:isDragged="draggedSession && (String(session.id) === String(draggedSession.id))",
				:style="sessionStyles.get(session.id)",
				:showRoom="false",
				v-bind="talkSessionBindings",
				@startDragging="startDragging($event)",
				@stretchBreak="startStretchingBreak($event)",
				@stretchBreakStep="stepStretchingBreak($event)",
				@editSession="emit('editSession', enrichSessionForAction($event))",
				@deleteSession="emit('deleteSession', $event)",
				@assignMembers="emit('assignMembers', $event)",
				v-on="talkSessionListeners",
			)
		.stretch-conflict-indicator(v-for="(conflictStyle, conflictIdx) of stretchConflictIndicatorStyles", :key="conflictIdx", :style="conflictStyle")
			i.fa.fa-ban(aria-hidden="true")
		.availability(v-for="availability of visibleAvailabilities", :key="availabilityKey(availability)", :style="availabilityStyles.get(availabilityKey(availability))", :class="availability.active ? ['active'] : []")
	#hidden-rooms.no-print(v-if="hiddenRooms.length")
		.hidden-rooms-header
			i.fa.fa-eye-slash
			span.hidden-rooms-title {{ $t('Hidden rooms') }}
			span.hidden-rooms-badge {{ hiddenRooms.length }}
		.room-list
			.room-entry(v-for="room of hiddenRooms", :key="room.id", @click="hiddenRooms.splice(hiddenRooms.indexOf(room), 1)", :title="$t('Click to show room')")
				span.room-name {{ getLocalizedString(room.name) }}
				button.show-room-btn(type="button", @click.stop="hiddenRooms.splice(hiddenRooms.indexOf(room), 1)", :aria-label="$t('Show room')", :title="$t('Show room')")
					i.fa.fa-eye(aria-hidden="true")
</template>

<script lang="ts" setup>
import { ref, computed, watch, onMounted, onUnmounted, nextTick } from 'vue'
import moment, { Moment } from 'moment-timezone'
import TalkSession from './Session.vue'
import ShiftSession from '~/teamshifts-adapter/Session.vue'
import { resolveMode, computeShiftColumnLayout, buildShiftGridTemplateColumns, computeShiftOverlapSubcolumn, assignRoomTracks } from '~/teamshifts-adapter'
import { getLocalizedString } from '~/utils'
import { translate as $t } from '~/lib/i18n'

const mode = resolveMode()
const Session = mode === 'shifts' || mode === 'public-shifts' ? ShiftSession : TalkSession

interface Room {
  id: string
  name: string | Record<string, string>
  description?: Record<string, string>
}

interface Speaker {
  name: string
  code: string
}

interface SessionDatum {
  id: number | string
  code?: string
  title?: string | Record<string, string>
  speakers?: Speaker[]
  room: Room
  start: Moment
  end: Moment
  duration: number
  state?: string
  track?: { name: string | Record<string, string>; color?: string }
  abstract?: string
  groupSessions?: SessionDatum[]
  [key: string]: string | number | boolean | Record<string, string> | Speaker[] | Room | Moment | { name: string | Record<string, string>; color?: string } | SessionDatum[] | undefined
}

interface BreakGroup {
  sessions: SessionDatum[]
  rooms: Room[]
  startRoomIndex: number
  endRoomIndex: number
}

interface Availability {
  room: Room
  start: Moment
  end: Moment
  active?: boolean
  type?: string
  [key: string]: string | boolean | Room | Moment | undefined
}

interface Timeslice {
  date: Moment
  name: string
  hasSession?: boolean
  hasStart?: boolean
  hasEnd?: boolean
  isExpanded?: boolean
  datebreak?: boolean
  gap?: boolean
  isStepAligned?: boolean
  iso?: string
  label?: string
  classes?: { datebreak: boolean; gap: boolean; expandable: boolean }
  style?: Record<string, string>
  separatorStyle?: Record<string, string>
}

interface CachedRoom {
  left: number
  right: number
  room: Room
  roomIndex: number
}

interface CachedSlice {
  top: number
  bottom: number
  time: Moment
  name: string
}

interface HoverSlice {
  time: Moment
  name: string
  roomIndex: number
  room: Room
  duration: number
}

interface DragStartData {
  x: number
  y: number
  session: SessionDatum
  now: Moment
  grabRoomOffset: number
  spanCount: number
  groupIds: Set<string>
  groupSnapshotKey: string
}

interface DragEventPayload {
  session: SessionDatum
  event: PointerEvent
}

const props = defineProps<{
  sessions: SessionDatum[]
  availabilities: {
    rooms?: Record<string, { start: string; end: string }[]>
    talks?: Record<string, { start: string; end: string }[]>
  }
  warnings: Record<string, { message: string }[]>
  start: Moment
  end: Moment
  rooms: Room[]
  currentDay: Moment | null
  draggedSession: SessionDatum | null
  density: 'compact' | 'default' | 'comfortable'
  timeDensityMinutes: number
  allowOverlap?: boolean
  canEdit?: boolean
  canStretch?: boolean
  isUnassigning?: boolean
  pendingRoomIds?: string[]
}>()

const emit = defineEmits([
  'startDragging',
  'editSession',
  'deleteSession',
  'assignMembers',
  'unscheduleSession',
  'createSession',
  'rescheduleSession',
  'changeDay',
  'stretchBreakDrop',
  'stretchBreakDurationDrop',
  'actionError'
])

const talkSessionBindings = mode === 'talks' ? { allowUnschedule: true } : {}
const talkSessionListeners = mode === 'talks'
  ? { unscheduleSession: (session: SessionDatum) => emit('unscheduleSession', session) }
  : {}

const rootEl = ref<HTMLElement | null>(null)
const grid = ref<HTMLElement | null>(null)
const scrolledDay = ref<Moment | null>(null)
const hoverSlice = ref<HoverSlice | null>(null)
const expandedTimes = ref<Moment[]>([])
const gridOffset = ref(0)
const dragScrollTimer = ref<ReturnType<typeof setInterval> | null>(null)
const dragStart = ref<DragStartData | null>(null)
const hiddenRooms = ref<Room[]>([])
const timesliceRefs = ref<HTMLElement[]>([])
const stretchingBreak = ref<{
  session: SessionDatum
  spanSessions: SessionDatum[]
  spanRooms: Room[]
  direction: 'left' | 'right' | 'bottom'
  anchorRoomId: string | number
  pointerId: number
  isRtl: boolean
  sourceSignature: string
  sourceRoomId: string
  sourceSpanKey: string
  pointerMinutesOffset?: number
} | null>(null)
const stretchTargetRoomId = ref<string | number | null>(null)
const stretchTargetEnd = ref<Moment | null>(null)

const stretchAnchorRoomIndex = computed(() => {
  if (!stretchingBreak.value) return -1
  return visibleRooms.value.findIndex(
    (r) => String(r.id) === String(stretchingBreak.value?.anchorRoomId)
  )
})

const stretchTargetRoomIndex = computed(() => {
  if (stretchTargetRoomId.value === null) return -1
  return visibleRooms.value.findIndex(
    (r) => String(r.id) === String(stretchTargetRoomId.value)
  )
})
const getIsRtl = (): boolean => {
  if (typeof document === 'undefined') return false
  return document.documentElement.dir === 'rtl' || document.documentElement.classList.contains('rtl')
}

let cachedGrid: {
  rooms: CachedRoom[]
  slices: CachedSlice[]
} | null = null
let cachedScrollTop = 0
let cachedScrollLeft = 0
let dragPointerY = 0
const previewStyle = ref<Record<string, string>>({})
const cornerRoomStyle = { 'grid-area': '1 / 1 / auto / auto' }
const NO_WARNINGS: { message: string }[] = []

watch(() => props.draggedSession, (val) => {
  if (!val) {
    hoverSlice.value = null
    cachedGrid = null
    dragStart.value = null
  }
})

watch(() => props.canStretch, (allowed) => {
  if (!allowed) {
    cancelStretching()
  }
})

watch(() => props.isUnassigning, (val) => {
  if (val) {
    hoverSlice.value = null
  }
})


function applyRoomFocusFromQuery() {
  const params = new URLSearchParams(window.location.search)
  const roomParam = params.get('room')
  if (!roomParam || !props.rooms?.length) return
  const focusId = String(roomParam)
  const focusRoom = props.rooms.find((room) => String(room.id) === focusId)
  if (!focusRoom) return
  hiddenRooms.value = props.rooms.filter((room) => room !== focusRoom)
}

watch(() => props.rooms, () => applyRoomFocusFromQuery(), { immediate: true })

let observer: IntersectionObserver | null = null
const layoutObservers: ResizeObserver[] = []
let windowResizeListener: (() => void) | null = null
let gridOffsetFrame: number | null = null

const refreshGridOffset = () => {
  cachedGrid = null
  if (grid.value) {
    gridOffset.value = grid.value.getBoundingClientRect().left
  }
}

const scheduleRefreshGridOffset = () => {
  cachedGrid = null
  if (gridOffsetFrame !== null) {
    return
  }
  gridOffsetFrame = requestAnimationFrame(() => {
    gridOffsetFrame = null
    refreshGridOffset()
  })
}

const observeElementResize = (element: HTMLElement | null) => {
  if (!element || typeof ResizeObserver === 'undefined') {
    return
  }
  const resizeObserver = new ResizeObserver(scheduleRefreshGridOffset)
  resizeObserver.observe(element)
  layoutObservers.push(resizeObserver)
}

const hasValidPosition = (session: SessionDatum): boolean => {
  return !!(session.room && session.start && session.end)
}

const getSliceName = (date: Moment): string => `slice-${date.format('MM-DD-HH-mm')}`

const sessionsByRoom = computed(() => {
  const map = new Map<string, { id: number | string; start: number; end: number }[]>()
  for (const session of props.sessions) {
    if (!session.start || !session.end || !session.room) continue
    const key = String(session.room.id)
    const list = map.get(key)
    const entry = { id: session.id, start: session.start.valueOf(), end: session.end.valueOf() }
    if (list) list.push(entry)
    else map.set(key, [entry])
  }
  return map
})

const areRoomsContiguous = (startRoomIdx: number, endRoomIdx: number): boolean => {
  for (let i = startRoomIdx; i < endRoomIdx; i++) {
    const currAllIdx = props.rooms.findIndex((r) => String(r.id) === String(visibleRooms.value[i]?.id))
    const nextAllIdx = props.rooms.findIndex((r) => String(r.id) === String(visibleRooms.value[i + 1]?.id))
    if (currAllIdx === -1 || nextAllIdx !== currAllIdx + 1) return false
  }
  return true
}

const hoverSliceLegal = computed(() => {
  if (!hoverSlice.value || !hoverSlice.value.room || !props.draggedSession) return false
  if (props.allowOverlap) return true
  const start = hoverSlice.value.time.valueOf()
  const end = start + props.draggedSession.duration * 60_000
  const spanCount = dragStart.value?.spanCount ?? 1
  const grabOffset = dragStart.value?.grabRoomOffset ?? 0
  const groupIds = dragStart.value?.groupIds ?? new Set([String(props.draggedSession.id)])
  const startRoomIdx = hoverSlice.value.roomIndex - grabOffset
  const endRoomIdx = startRoomIdx + spanCount - 1
  if (startRoomIdx < 0 || endRoomIdx >= visibleRooms.value.length) return false
  if (spanCount > 1 && !areRoomsContiguous(startRoomIdx, endRoomIdx)) return false

  for (let i = startRoomIdx; i <= endRoomIdx; i++) {
    const targetRoom = visibleRooms.value[i]
    const list = sessionsByRoom.value.get(String(targetRoom.id))
    if (!list) continue
    for (const session of list) {
      if (groupIds.has(String(session.id))) continue
      if (session.start < end && session.end > start) return false
    }
  }
  return true
})

function timeStepMinutes(): number {
  const step = props.timeDensityMinutes || 30
  return step > 0 ? step : 30
}

const timeslices = computed<Timeslice[]>(() => {
  const minimumSliceMins = timeStepMinutes()
  const slices: Timeslice[] = []
  const slicesLookup: Record<string, Timeslice> = {}

  const pushSlice = (
    date: Moment,
    params: Partial<Pick<Timeslice, 'hasStart' | 'hasEnd' | 'hasSession' | 'isExpanded'>> = {}
  ) => {
    const name = getSliceName(date)
    let slice = slicesLookup[name]
    if (slice) {
      slice.hasSession = slice.hasSession || !!params.hasSession
      slice.hasStart = slice.hasStart || !!params.hasStart
      slice.hasEnd = slice.hasEnd || !!params.hasEnd
      slice.isExpanded = slice.isExpanded || !!params.isExpanded
    } else {
      slice = {
        date,
        name,
        hasSession: !!params.hasSession,
        hasStart: !!params.hasStart,
        hasEnd: !!params.hasEnd,
        isExpanded: !!params.isExpanded,
        datebreak: date.isSame(date.clone().startOf('day')),
      }
      slices.push(slice)
      slicesLookup[name] = slice
    }
  }

  if (!props.start?.isValid() || !props.end?.isValid()) return []

  const day = props.start.clone().startOf('day')
  const lastDay = props.end.clone().startOf('day')
  while (day.isSameOrBefore(lastDay, 'day')) {
    pushSlice(day.clone())
    let fromMinute = 9 * 60
    let toMinute = 19 * 60
    for (const session of props.sessions) {
      if (!session.start?.isValid() || !session.end?.isValid()) continue
      if (!session.start.isSame(day, 'day') && !session.end.isSame(day, 'day')) continue
      const startMinute = Math.max(0, session.start.diff(day, 'minutes'))
      const endMinute = session.end.diff(day, 'minutes')
      fromMinute = Math.min(fromMinute, Math.floor(startMinute / minimumSliceMins) * minimumSliceMins)
      toMinute = Math.max(toMinute, Math.ceil(endMinute / minimumSliceMins) * minimumSliceMins)
    }
    fromMinute = Math.max(0, fromMinute)
    toMinute = Math.min(24 * 60, Math.max(toMinute, fromMinute))
    for (let minute = fromMinute; minute <= toMinute && minute < 24 * 60; minute += minimumSliceMins) {
      if (minute === 0) continue
      pushSlice(day.clone().add(minute, 'minutes'))
    }
    for (const session of props.sessions) {
      if (!session.start?.isValid() || !session.end?.isValid()) continue
      if (session.start.isSame(day, 'day')) {
        pushSlice(session.start.clone(), { hasStart: true, hasSession: true })
      }
      if (session.end.isSame(day, 'day') && !session.end.isSame(day)) {
        pushSlice(session.end.clone(), { hasEnd: true })
      }
    }
    for (const expanded of expandedTimes.value) {
      if (expanded.isValid() && expanded.isSame(day, 'day')) pushSlice(expanded, { isExpanded: true })
    }
    day.add(1, 'day')
  }

  slices.sort((a, b) => a.date.valueOf() - b.date.valueOf())
  return slices
})

const isSliceStepAligned = (slice: Timeslice, stepMinutes: number): boolean => {
  return Boolean(slice.datebreak || slice.isExpanded || slice.date.minute() % stepMinutes === 0)
}

const visibleTimeslices = computed<Timeslice[]>(() => {
  const minimumSliceMins = timeStepMinutes()
  return timeslices.value.map((slice, index) => {
    const nextSlice = timeslices.value[index + 1]
    const expandable = !!nextSlice && nextSlice.date.diff(slice.date, 'minutes') > minimumSliceMins
    const isStepAligned = isSliceStepAligned(slice, minimumSliceMins)
    return {
      ...slice,
      isStepAligned,
      iso: slice.date.format(),
      label: slice.datebreak ? slice.date.format('ddd[\n]DD. MMM') : slice.date.format('LT'),
      classes: {
        datebreak: !!slice.datebreak,
        gap: !!slice.gap,
        expandable,
      },
      style: { 'grid-area': `${slice.name} / 1 / auto / auto` },
      separatorStyle: { 'grid-area': `${slice.name} / 1 / auto / -1` },
    }
  })
})

const densityScale = computed(() => {
  if (props.density === 'compact') return 0.65
  if (props.density === 'comfortable') return 1.4
  return 1
})

const rowHeightPx = computed(() => {
  const step = timeStepMinutes()
  return Math.round(120 * (step / 30) * densityScale.value)
})

const floorToStep = (date: Moment): Moment => {
  const step = timeStepMinutes()
  const dayStart = date.clone().startOf('day')
  const minutes = date.diff(dayStart, 'minutes')
  return dayStart.add(Math.floor(minutes / step) * step, 'minutes')
}

const gridRowSpan = (start: Moment, end: Moment): string => {
  const slices = timeslices.value
  const exactName = getSliceName(start)
  const startName = slices.some((slice) => slice.name === exactName) ? exactName : getSliceName(floorToStep(start))
  const endMs = end.valueOf()
  for (const slice of slices) {
    if (slice.date.valueOf() < endMs) continue
    if (slice.name === startName) return startName
    return `${startName} / ${slice.name}`
  }
  const last = slices[slices.length - 1]
  if (last && last.name !== startName) return `${startName} / ${last.name}`
  return startName
}

const visibleRooms = computed(() => {
  return props.rooms.filter(room => !hiddenRooms.value.includes(room))
})

const visibleSessions = computed(() => {
  return props.sessions.filter(session => !hiddenRooms.value.includes(session.room))
})

const shiftMinColWidth = computed(() => '320px')

const shiftColumnLayout = computed(() => {
  if (!props.allowOverlap) return new Map()
  return computeShiftColumnLayout(visibleRooms.value as any[], props.sessions as any[])
})

const shiftTrackMap = computed(() => {
  if (!props.allowOverlap) return new Map()
  const merged = new Map<number | string, number>()
  for (const room of visibleRooms.value) {
    const tracks = assignRoomTracks(room.id, props.sessions as any[])
    for (const [id, track] of tracks) merged.set(id, track)
  }
  return merged
})

const sliceMetrics = computed(() => {
  const scale = densityScale.value
  const height = rowHeightPx.value
  const step = timeStepMinutes()
  const shortRowMin = props.density === 'compact' ? 26 : props.density === 'comfortable' ? 42 : 34
  const slices = timeslices.value

  const shortSingleSliceIndices = new Set<number>()
  for (let i = 0; i < slices.length; i++) {
    const curr = slices[i]
    const next = slices[i + 1]
    if (!next) continue
    const sliceMins = next.date.diff(curr.date, 'minutes')
    if (sliceMins <= 0 || sliceMins >= step) continue
    const currMs = curr.date.valueOf()
    const nextMs = next.date.valueOf()
    const hasSingleSliceSession = visibleSessions.value.some(
      (s) => s.start && s.end && s.start.valueOf() >= currMs && s.end.valueOf() <= nextMs && s.end.diff(s.start, 'minutes') <= 15
    )
    if (hasSingleSliceSession) {
      shortSingleSliceIndices.add(i)
    }
  }

  const sliceHeights = slices.map((slice, index) => {
    const labelMin = slice.datebreak
      ? Math.round(52 * scale)
      : isSliceStepAligned(slice, step)
        ? Math.round(36 * scale)
        : 0
    const next = slices[index + 1]
    const minutes = next ? next.date.diff(slice.date, 'minutes') : step
    const proportional = minutes > 0 && minutes < step ? Math.round(height * (minutes / step)) : height
    const minNeeded = shortSingleSliceIndices.has(index) ? Math.max(proportional, shortRowMin) : proportional
    return Math.max(minNeeded, labelMin)
  })

  // Keep step intervals (e.g., 30 min) uniform when an early sub-slice expands for a short pill
  for (let i = 0; i < slices.length - 1; i++) {
    if (!shortSingleSliceIndices.has(i)) continue
    const curr = slices[i]
    const next = slices[i + 1]
    if (curr.datebreak || isSliceStepAligned(next, step)) continue
    const following = slices[i + 2]
    const currMins = next.date.diff(curr.date, 'minutes')
    const nextMins = following ? following.date.diff(next.date, 'minutes') : 0
    if (currMins <= 0 || nextMins <= 0 || currMins + nextMins > step) continue
    const targetCombined = Math.round(height * ((currMins + nextMins) / step))
    const excess = sliceHeights[i] + sliceHeights[i + 1] - targetCombined
    if (excess > 0) {
      const floorNext = shortSingleSliceIndices.has(i + 1) ? shortRowMin : Math.round(24 * scale)
      sliceHeights[i + 1] = Math.max(floorNext, sliceHeights[i + 1] - excess)
    }
  }

  return { slices, sliceHeights }
})

const gridStyle = computed(() => {
  const scale = densityScale.value
  let rows = `[header] ${Math.round(52 * scale)}px `
  const { slices, sliceHeights } = sliceMetrics.value
  rows += slices.map((slice, index) => `[${slice.name}] minmax(${sliceHeights[index]}px, auto)`).join(' ')

  if (props.allowOverlap && visibleRooms.value.length) {
    return {
      'grid-template-columns': buildShiftGridTemplateColumns(visibleRooms.value, props.sessions as any[], shiftMinColWidth.value),
      'grid-template-rows': rows,
    }
  }

  return {
    '--total-rooms': visibleRooms.value.length.toString(),
    'grid-template-rows': rows,
  }
})

const findSpanConflicts = (
  startIdx: number,
  endIdx: number,
  startMs: number,
  endMs: number,
  excludedIds: Set<string>,
): number[] => {
  if (props.allowOverlap) return []
  const minIdx = Math.min(startIdx, endIdx)
  const maxIdx = Math.max(startIdx, endIdx)
  const conflicting: number[] = []
  for (let i = minIdx; i <= maxIdx; i++) {
    const room = visibleRooms.value[i]
    if (!room) continue
    const list = sessionsByRoom.value.get(String(room.id))
    if (!list) continue
    const hasConflict = list.some(
      (item) => !excludedIds.has(String(item.id)) && item.start < endMs && item.end > startMs
    )
    if (hasConflict) conflicting.push(i)
  }
  return conflicting
}

const stretchConflictIndices = computed<number[]>(() => {
  if (props.allowOverlap || !stretchingBreak.value) return []
  const s = stretchingBreak.value.session
  if (!s.start || !s.end) return []
  const spanIds = new Set(stretchingBreak.value.spanSessions.map((item) => String(item.id)))

  if (stretchingBreak.value.direction === 'bottom') {
    if (!stretchTargetEnd.value) return []
    const roomIndices = stretchingBreak.value.spanRooms
      .map((r) => visibleRooms.value.findIndex((vr) => String(vr.id) === String(r.id)))
      .filter((idx) => idx !== -1)
    if (!roomIndices.length) return []
    return findSpanConflicts(
      Math.min(...roomIndices),
      Math.max(...roomIndices),
      moment(s.start).valueOf(),
      stretchTargetEnd.value.valueOf(),
      spanIds,
    )
  }

  if (stretchTargetRoomId.value === null) return []
  const anchor = stretchAnchorRoomIndex.value
  const target = stretchTargetRoomIndex.value
  if (anchor === -1 || target === -1) return []
  return findSpanConflicts(anchor, target, moment(s.start).valueOf(), moment(s.end).valueOf(), spanIds)
})

const hasPendingStretchRoom = (roomsToCheck: Room[]): boolean => {
  if (!props.pendingRoomIds?.length) return false
  const pending = new Set(props.pendingRoomIds.map(String))
  return roomsToCheck.some((r) => pending.has(String(r.id)))
}

const stretchConflicted = computed(() => {
  if (stretchConflictIndices.value.length > 0) return true
  if (props.allowOverlap || !stretchingBreak.value || stretchingBreak.value.direction === 'bottom') return false
  const anchor = stretchAnchorRoomIndex.value
  const target = stretchTargetRoomIndex.value
  return anchor !== -1 && target !== -1 && !areRoomsContiguous(Math.min(anchor, target), Math.max(anchor, target))
})

const stretchConflictIndicatorStyles = computed<Record<string, string | number>[]>(() => {
  if (!stretchingBreak.value || !stretchConflictIndices.value.length) return []
  const s = stretchingBreak.value.session
  if (!s.start || !s.end) return []
  const endMoment =
    stretchingBreak.value.direction === 'bottom' && stretchTargetEnd.value
      ? stretchTargetEnd.value
      : moment(s.end)
  const rowSpan = gridRowSpan(moment(s.start), endMoment)
  return stretchConflictIndices.value.map((roomIdx) => {
    const col = roomIdx + 2
    return {
      'grid-row': rowSpan,
      'grid-column': `${col} / ${col + 1}`,
    }
  })
})

const gridClasses = computed(() => {
  const result: string[] = []
  if (props.draggedSession) result.push('is-dragging')
  if (hoverSlice.value && props.draggedSession && !hoverSliceLegal.value) result.push('illegal-hover')
  if (stretchingBreak.value) {
    result.push('is-stretching-break')
    if (stretchingBreak.value.direction === 'bottom') result.push('is-stretching-duration')
  }
  if (stretchingBreak.value && stretchConflicted.value) result.push('illegal-stretch')
  return result
})

const availabilitySlices = computed<Availability[]>(() => {
  const avails: Availability[] = []
  if (!visibleTimeslices.value.length) return avails
  const earliestStart = visibleTimeslices.value[0].date
  const latestEnd = visibleTimeslices.value[visibleTimeslices.value.length - 1].date
  const draggedAvails: Array<{ start: Moment; end: Moment }> = []

  if (props.draggedSession && props.availabilities.talks?.[props.draggedSession.id as any]) {
    for (const avail of props.availabilities.talks[props.draggedSession.id as any]) {
      draggedAvails.push({
        start: moment(avail.start),
        end: moment(avail.end),
      })
    }
  }

  for (const room of visibleRooms.value) {
    if (!props.availabilities.rooms?.[room.id] || !props.availabilities.rooms[room.id].length) {
      avails.push({ room, start: earliestStart, end: latestEnd })
    } else {
      for (const avail of props.availabilities.rooms[room.id]) {
        avails.push({
          room,
          start: moment(avail.start),
          end: moment(avail.end),
        })
      }
    }

    for (const avail of draggedAvails) {
      avails.push({
        room,
        start: avail.start,
        end: avail.end,
        active: true,
      })
    }
  }

  return avails
})

const scrollParent = computed<HTMLElement | null>(() => rootEl.value?.parentElement ?? null)

const staticOffsetTop = computed(() => {
  if (!rootEl.value?.parentElement) return 0
  const rect = rootEl.value.parentElement.getBoundingClientRect()
  return rect.top
})

watch([visibleRooms, visibleTimeslices, gridStyle], () => {
  cachedGrid = null
})

const getRoomIdsForSession = (session: SessionDatum): string => {
  return typeof session.room === 'object' && session.room !== null ? String(session.room.id) : String(session.room)
}

const getBreakTitleKey = (title: unknown): string => {
  if (typeof title === 'string') return JSON.stringify([['en', title]])
  if (title && typeof title === 'object') {
    const entries = Object.entries(title as Record<string, unknown>)
      .filter(([, v]) => v != null && String(v) !== '')
      .map(([k, v]) => [k, String(v)] as [string, string])
      .sort(([a], [b]) => a.localeCompare(b))
    return JSON.stringify(entries)
  }
  return ''
}

const getBreakSignature = (session: SessionDatum): string | null => {
  if (props.allowOverlap || session.code || !session.room || !session.start || !session.end) {
    return null
  }
  return `${session.start.valueOf()}|${session.end.valueOf()}|${getBreakTitleKey(session.title)}`
}

const breakGrouping = computed(() => {
  const groupByLeadId = new Map<string, BreakGroup>()
  const leadIdByMemberId = new Map<string, string>()

  if (props.allowOverlap) {
    return {
      renderedSessions: visibleSessions.value,
      groupByLeadId,
      leadIdByMemberId,
    }
  }

  const allRoomIndexById = new Map<string, number>()
  props.rooms.forEach((room, idx) => {
    allRoomIndexById.set(String(room.id), idx)
  })

  const breaksByRoomId = new Map<string, SessionDatum[]>()
  for (const session of visibleSessions.value) {
    if (!hasValidPosition(session) || getBreakSignature(session) === null) continue
    const key = getRoomIdsForSession(session)
    const list = breaksByRoomId.get(key)
    if (list) list.push(session)
    else breaksByRoomId.set(key, [session])
  }

  const consumedIds = new Set<string>()
  for (let roomIdx = 0; roomIdx < visibleRooms.value.length; roomIdx++) {
    const room = visibleRooms.value[roomIdx]
    const roomBreaks = breaksByRoomId.get(String(room.id))
    if (!roomBreaks) continue
    for (const session of roomBreaks) {
      const leadId = String(session.id)
      if (consumedIds.has(leadId)) continue
      const sig = getBreakSignature(session)
      if (!sig) continue

      const groupSessions: SessionDatum[] = [session]
      const groupRooms: Room[] = [room]
      let prevAllIdx = allRoomIndexById.get(String(room.id)) ?? -1

      for (let nextIdx = roomIdx + 1; nextIdx < visibleRooms.value.length; nextIdx++) {
        const nextRoom = visibleRooms.value[nextIdx]
        const nextAllIdx = allRoomIndexById.get(String(nextRoom.id)) ?? -1
        if (prevAllIdx === -1 || nextAllIdx !== prevAllIdx + 1) break
        const nextBreaks = breaksByRoomId.get(String(nextRoom.id))
        const match = nextBreaks?.find(
          (candidate) => !consumedIds.has(String(candidate.id)) && getBreakSignature(candidate) === sig
        )
        if (!match) break
        consumedIds.add(String(match.id))
        groupSessions.push(match)
        groupRooms.push(nextRoom)
        prevAllIdx = nextAllIdx
      }

      consumedIds.add(leadId)
      const group: BreakGroup = {
        sessions: groupSessions,
        rooms: groupRooms,
        startRoomIndex: roomIdx,
        endRoomIndex: roomIdx + groupRooms.length - 1,
      }
      groupByLeadId.set(leadId, group)
      for (const member of groupSessions) {
        leadIdByMemberId.set(String(member.id), leadId)
      }
    }
  }

  const renderedSessions = visibleSessions.value.filter((session) => {
    const id = String(session.id)
    return !leadIdByMemberId.has(id) || groupByLeadId.has(id)
  })

  return {
    renderedSessions,
    groupByLeadId,
    leadIdByMemberId,
  }
})

const enrichSessionForAction = (session: SessionDatum): SessionDatum => {
  const group = breakGrouping.value.groupByLeadId.get(String(session.id))
  if (!group || group.sessions.length <= 1) return session
  return {
    ...session,
    groupSessions: group.sessions,
  }
}

const visibleAvailabilities = computed(() => {
  const result: Availability[] = []
  for (const avail of availabilitySlices.value) {
    if (hiddenRooms.value.includes(avail.room)) continue
    const start = visibleTimeslices.value.find(slice => slice.date.isSameOrAfter(avail.start))
    const end = visibleTimeslices.value.find(slice => slice.date.isSameOrAfter(avail.end))
    if (!start || !end) continue
    result.push({
      room: avail.room,
      start: start.date,
      end: end.date,
      active: avail.active,
    })
  }
  return result
})

const setTimesliceRef = (el: HTMLElement | null) => {
  if (el && !timesliceRefs.value.includes(el)) timesliceRefs.value.push(el)
}

const getDragGroupState = (session: SessionDatum, fromLive = false) => {
  const id = String(session.id)
  const liveLeadId = breakGrouping.value.leadIdByMemberId.get(id) ?? id
  const liveGroup = breakGrouping.value.groupByLeadId.get(liveLeadId)
  const anchor = fromLive
    ? (liveGroup?.sessions[0] ?? visibleSessions.value.find((s) => String(s.id) === id))
    : session
  if (!anchor) return null
  const members = liveGroup ? liveGroup.sessions : [anchor]
  const startMs = anchor.start ? moment(anchor.start).valueOf() : ''
  const endMs = anchor.end ? moment(anchor.end).valueOf() : ''
  const roomKey = members.map((m) => getRoomIdsForSession(m)).join(',')
  return {
    ids: new Set(members.map((m) => String(m.id))),
    snapshotKey: `${startMs}|${endMs}|${roomKey}`,
  }
}

const startDragging = ({ session, event }: DragEventPayload) => {
  refreshGridOffset()
  dragPointerY = event.clientY
  const group = breakGrouping.value.groupByLeadId.get(String(session.id))
  const spanCount = group ? group.rooms.length : 1
  let grabRoomOffset = 0
  if (group && spanCount > 1) {
    const slot = getTimeAndRoomFromPoint(event.clientX, event.clientY)
    const pointerRoomIdx = slot?.roomIndex ?? cachedGrid?.rooms.find((r) => event.clientX >= r.left && event.clientX < r.right)?.roomIndex
    if (pointerRoomIdx !== undefined) {
      grabRoomOffset = Math.max(0, Math.min(spanCount - 1, pointerRoomIdx - group.startRoomIndex))
    }
  }
  const actionSession = enrichSessionForAction(session)
  const dragState = session.id != null ? getDragGroupState(session) : null
  dragStart.value = {
    x: event.clientX,
    y: event.clientY,
    session: actionSession,
    now: moment(),
    grabRoomOffset,
    spanCount,
    groupIds: dragState?.ids ?? new Set(),
    groupSnapshotKey: dragState?.snapshotKey ?? '',
  }
  emit('startDragging', { event, session: actionSession })
}

const buildStretchDropPayload = (
  leadSession: SessionDatum,
  spanSessions: SessionDatum[],
  spanRooms: Room[],
  startIdx: number,
  endIdx: number,
  conflicted: boolean,
) => {
  const minIdx = Math.min(startIdx, endIdx)
  const maxIdx = Math.max(startIdx, endIdx)
  const newRooms = startIdx !== -1 && endIdx !== -1
    ? visibleRooms.value.slice(minIdx, maxIdx + 1)
    : []
  const hiddenRoomGap = newRooms.length > 1 && !areRoomsContiguous(minIdx, maxIdx)
  if (conflicted || hiddenRoomGap) {
    return {
      session: leadSession,
      targetRooms: [] as Room[],
      removeSessions: [] as SessionDatum[],
      conflicted: Boolean(conflicted),
      hiddenRoomGap,
    }
  }
  const oldRoomIds = new Set(spanRooms.map((r) => String(r.id)))
  const newRoomIds = new Set(newRooms.map((r) => String(r.id)))
  const targetRooms = newRooms.filter((r) => !oldRoomIds.has(String(r.id)))
  const removeSessions = spanSessions.filter((s) => !newRoomIds.has(getRoomIdsForSession(s)))
  return {
    session: leadSession,
    targetRooms,
    removeSessions,
    conflicted: false,
    hiddenRoomGap: false,
  }
}

const isStretchEnabled = (): boolean =>
  Boolean(props.canStretch) && !props.allowOverlap && !window.matchMedia?.('(hover: none), (pointer: coarse)').matches

const getDurationSnapStep = (): number => Math.min(5, timeStepMinutes())

const getDurationStretchBounds = (start: Moment, currentEnd: Moment) => {
  const snapStep = getDurationSnapStep()
  const currentDuration = Math.max(0, currentEnd.diff(start, 'minutes'))
  const minDuration = currentDuration > 0 ? Math.min(snapStep, currentDuration) : snapStep
  const maxDuration = Math.max(minDuration, start.clone().startOf('day').add(1, 'day').diff(start, 'minutes'))
  return { snapStep, minDuration, maxDuration }
}

const getDurationStretchHeightPx = (start: Moment, targetEnd: Moment): number => {
  const { slices, sliceHeights } = sliceMetrics.value
  const step = timeStepMinutes()
  const pxPerMin = rowHeightPx.value / step
  const marginY = props.density === 'compact' ? 3 : props.density === 'comfortable' ? 6 : 4
  const minCardHeight = props.density === 'compact' ? 20 : props.density === 'comfortable' ? 30 : 26
  const startMs = start.valueOf()
  const endMs = targetEnd.valueOf()
  let totalHeight = 0
  let coveredUntilMs = startMs

  for (let i = 0; i < slices.length; i++) {
    const slice = slices[i]
    if (!slice.date.isSame(start, 'day')) continue
    const sliceStartMs = slice.date.valueOf()
    if (sliceStartMs >= endMs) break
    const next = slices[i + 1]
    const nextMs =
      next && next.date.isSame(start, 'day')
        ? next.date.valueOf()
        : sliceStartMs + step * 60_000
    if (nextMs <= startMs) continue
    const overlapStartMs = Math.max(sliceStartMs, startMs)
    const overlapEndMs = Math.min(nextMs, endMs)
    if (overlapEndMs > overlapStartMs) {
      const sliceDurationMs = Math.max(60_000, nextMs - sliceStartMs)
      totalHeight += sliceHeights[i] * ((overlapEndMs - overlapStartMs) / sliceDurationMs)
      coveredUntilMs = Math.max(coveredUntilMs, overlapEndMs)
    }
  }

  if (endMs > coveredUntilMs) {
    totalHeight += ((endMs - coveredUntilMs) / 60_000) * pxPerMin
  }

  return Math.max(minCardHeight, Math.round(totalHeight - marginY * 2))
}

const clientYToRawMinutes = (clientY: number, start: Moment): number | null => {
  if (!cachedGrid) {
    getTimeAndRoomFromPoint(0, clientY)
  } else {
    syncCachedGridToScroll()
  }
  if (!cachedGrid) return null

  const daySlices = cachedGrid.slices.filter((slice) => slice.time.isSame(start, 'day'))
  if (!daySlices.length) return null

  const step = timeStepMinutes()
  const matchedIdx = daySlices.findIndex((slice) => clientY >= slice.top && clientY < slice.bottom)
  if (matchedIdx !== -1) {
    const slice = daySlices[matchedIdx]
    const nextSlice = daySlices[matchedIdx + 1]
    const sliceMins = nextSlice ? Math.max(1, nextSlice.time.diff(slice.time, 'minutes')) : step
    const frac = (clientY - slice.top) / Math.max(1, slice.bottom - slice.top)
    return slice.time.diff(start, 'minutes') + frac * sliceMins
  }
  if (clientY < daySlices[0].top) return 0
  const last = daySlices[daySlices.length - 1]
  const pxPerMin = Math.max(1, last.bottom - last.top) / step
  return last.time.diff(start, 'minutes') + step + (clientY - last.bottom) / pxPerMin
}

const startStretchingBreak = ({
  session,
  event,
  direction,
}: {
  session: SessionDatum
  event: PointerEvent
  direction: 'left' | 'right' | 'bottom'
}) => {
  if (!isStretchEnabled()) return
  const roomId = getRoomIdsForSession(session)
  const originRoom = visibleRooms.value.find((r) => String(r.id) === roomId)
  if (!originRoom) return
  const sourceSignature = getBreakSignature(session)
  if (!sourceSignature) return
  const group = breakGrouping.value.groupByLeadId.get(String(session.id))
  const spanRooms = group ? group.rooms : [originRoom]
  const spanSessions = group ? group.sessions : [session]
  if (hasPendingStretchRoom(spanRooms)) return
  const firstRoom = spanRooms[0]
  const lastRoom = spanRooms[spanRooms.length - 1]
  const rtl = getIsRtl()
  const anchorFirst = direction === 'bottom' || (direction === 'right') !== rtl
  const anchorRoomId = (anchorFirst ? firstRoom : lastRoom).id
  const initialTargetRoomId = (anchorFirst ? lastRoom : firstRoom).id

  refreshGridOffset()
  let pointerMinutesOffset = 0
  if (direction === 'bottom' && session.start && session.end) {
    const startMoment = moment(session.start)
    const endMoment = moment(session.end)
    const initialRaw = clientYToRawMinutes(event.clientY, startMoment)
    if (initialRaw !== null) {
      pointerMinutesOffset = endMoment.diff(startMoment, 'minutes') - initialRaw
    }
  }
  stretchingBreak.value = {
    session: {
      ...session,
      start: moment(session.start),
      end: moment(session.end),
    },
    spanSessions,
    spanRooms,
    direction,
    anchorRoomId,
    pointerId: event.pointerId,
    isRtl: rtl,
    sourceSignature,
    sourceRoomId: roomId,
    sourceSpanKey: spanSessions.map((s) => `${s.id}:${getRoomIdsForSession(s)}`).join('|'),
    pointerMinutesOffset,
  }
  stretchTargetRoomId.value = initialTargetRoomId
  stretchTargetEnd.value = direction === 'bottom' ? moment(session.end) : null
}

const updateStretchDuration = (clientY: number) => {
  if (!stretchingBreak.value || stretchingBreak.value.direction !== 'bottom') return
  const s = stretchingBreak.value.session
  if (!s.start || !s.end) return
  const start = moment(s.start)
  const origEnd = moment(s.end)

  const pointerRaw = clientYToRawMinutes(clientY, start)
  if (pointerRaw === null) return

  const origDuration = Math.max(0, origEnd.diff(start, 'minutes'))
  const rawMinutes = pointerRaw + (stretchingBreak.value.pointerMinutesOffset ?? 0)
  const { snapStep, minDuration, maxDuration } = getDurationStretchBounds(start, origEnd)
  let clampedMinutes: number
  if (Math.abs(rawMinutes - origDuration) < 0.5) {
    clampedMinutes = origDuration
  } else {
    const snappedMinutes = Math.round(rawMinutes / snapStep) * snapStep
    clampedMinutes = Math.max(minDuration, Math.min(maxDuration, snappedMinutes))
    if (rawMinutes > origDuration && clampedMinutes < origDuration) {
      clampedMinutes = Math.min(maxDuration, Math.ceil(rawMinutes / snapStep) * snapStep)
    }
  }
  stretchTargetEnd.value = start.clone().add(clampedMinutes, 'minutes')
}

const updateStretchRoom = (clientX: number, clientY: number) => {
  if (!stretchingBreak.value) return
  getTimeAndRoomFromPoint(clientX, clientY)
  if (cachedGrid) {
    syncCachedGridToScroll()
    const r = cachedGrid.rooms.find((room) => clientX >= room.left && clientX < room.right)
    if (r) {
      const rtl = stretchingBreak.value.isRtl
      const anchor = stretchAnchorRoomIndex.value
      if (anchor === -1) return
      const currentTargetIndex = visibleRooms.value.findIndex(
        (room) => String(room.id) === String(r.room.id)
      )
      if (currentTargetIndex === -1) return

      const disallowPastAnchor = (stretchingBreak.value.direction === 'left') !== rtl
        ? currentTargetIndex > anchor
        : currentTargetIndex < anchor
      stretchTargetRoomId.value = disallowPastAnchor ? stretchingBreak.value.anchorRoomId : r.room.id
    }
  }
}

const stopStretching = (event?: PointerEvent) => {
  if (!stretchingBreak.value) return
  if (event && event.pointerId !== undefined && event.pointerId !== stretchingBreak.value.pointerId) {
    return
  }
  if (!hasValidStretchSource(stretchingBreak.value)) {
    cancelStretching()
    return
  }
  const { session, spanSessions, spanRooms, direction } = stretchingBreak.value
  const conflicted = stretchConflicted.value

  if (direction === 'bottom') {
    if (stretchTargetEnd.value && session.start && session.end) {
      const start = moment(session.start)
      const prevEnd = moment(session.end)
      const nextEnd = stretchTargetEnd.value
      if (nextEnd.valueOf() !== prevEnd.valueOf()) {
        emit('stretchBreakDurationDrop', {
          session,
          spanSessions,
          start: start.format(),
          end: nextEnd.format(),
          duration: Math.max(1, nextEnd.diff(start, 'minutes')),
          conflicted,
        })
      }
    }
  } else {
    const anchorIndex = stretchAnchorRoomIndex.value
    const targetIndex = stretchTargetRoomIndex.value

    if (anchorIndex !== -1 && targetIndex !== -1) {
      const newRooms = visibleRooms.value.slice(Math.min(anchorIndex, targetIndex), Math.max(anchorIndex, targetIndex) + 1)
      if (hasPendingStretchRoom(spanRooms) || hasPendingStretchRoom(newRooms)) {
        emit('actionError', $t('Cannot stretch break: an operation is already pending for target room.'))
      } else {
        const oldRoomIds = new Set(spanRooms.map((r) => String(r.id)))
        const hasChanged = newRooms.length !== spanRooms.length || newRooms.some((r) => !oldRoomIds.has(String(r.id)))
        if (hasChanged) {
          emit('stretchBreakDrop', buildStretchDropPayload(session, spanSessions, spanRooms, anchorIndex, targetIndex, conflicted))
        }
      }
    }
  }

  stretchingBreak.value = null
  stretchTargetRoomId.value = null
  stretchTargetEnd.value = null
  cachedGrid = null
}

const cancelStretching = (event?: PointerEvent) => {
  if (!stretchingBreak.value) return
  if (event && event.pointerId !== undefined && event.pointerId !== stretchingBreak.value.pointerId) {
    return
  }
  stretchingBreak.value = null
  stretchTargetRoomId.value = null
  stretchTargetEnd.value = null
  cachedGrid = null
}

const hasValidStretchSource = (current: NonNullable<typeof stretchingBreak.value>): boolean => {
  const leadId = String(current.session.id)
  const liveSession = breakGrouping.value.renderedSessions.find((s) => String(s.id) === leadId)
  if (!liveSession) return false
  const liveGroup = breakGrouping.value.groupByLeadId.get(leadId)
  const liveSpan = liveGroup ? liveGroup.sessions : [liveSession]
  const liveSpanKey = liveSpan.map((s) => `${s.id}:${getRoomIdsForSession(s)}`).join('|')
  return (
    getBreakSignature(liveSession) === current.sourceSignature &&
    getRoomIdsForSession(liveSession) === current.sourceRoomId &&
    liveSpanKey === current.sourceSpanKey &&
    stretchAnchorRoomIndex.value !== -1
  )
}

let pendingKeyboardFocus: {
  direction: 'left' | 'right' | 'bottom'
  targetRoomId: string
  startMs: number
  prevEl: HTMLElement | null
} | null = null

const captureKeyboardStretchFocus = (direction: 'left' | 'right' | 'bottom', targetRoomId: string, startMs: number) => {
  const active = document.activeElement
  if (!(active instanceof HTMLElement) || !active.classList.contains('break-stretch-handle')) return
  pendingKeyboardFocus = { direction, targetRoomId, startMs, prevEl: active }
}

watch([breakGrouping, visibleRooms], () => {
  if (stretchingBreak.value && !hasValidStretchSource(stretchingBreak.value)) {
    cancelStretching()
  }
  if (!pendingKeyboardFocus) return
  const pending = pendingKeyboardFocus
  void nextTick(() => {
    const active = document.activeElement
    const movedElsewhere =
      active instanceof HTMLElement &&
      active !== pending.prevEl &&
      active !== document.body &&
      rootEl.value?.contains(active) &&
      !active.classList.contains('break-stretch-handle')
    if (movedElsewhere) {
      pendingKeyboardFocus = null
      return
    }
    const targetLead = breakGrouping.value.renderedSessions.find((s) => {
      if (s.code || !s.start || s.start.valueOf() !== pending.startMs) return false
      const g = breakGrouping.value.groupByLeadId.get(String(s.id))
      const firstRoom = g ? g.rooms[0] : s.room
      return String(firstRoom?.id ?? firstRoom) === pending.targetRoomId
    })
    if (!targetLead || !rootEl.value) return
    const handle = rootEl.value.querySelector(
      `.c-linear-schedule-session[data-session-id="${String(targetLead.id)}"] .break-stretch-handle.handle-${pending.direction}`
    )
    if (handle instanceof HTMLElement) {
      if (document.activeElement !== handle) handle.focus()
      if (!String(targetLead.id).startsWith('temp-')) {
        pendingKeyboardFocus = null
      }
    }
  })
})

const stepStretchingBreak = ({
  session,
  direction,
  delta,
}: {
  session: SessionDatum
  direction: 'left' | 'right' | 'bottom'
  delta: -1 | 1
}) => {
  if (!isStretchEnabled() || !session.start || !session.end) return
  const roomId = getRoomIdsForSession(session)
  const originRoom = visibleRooms.value.find((r) => String(r.id) === roomId)
  if (!originRoom) return
  const group = breakGrouping.value.groupByLeadId.get(String(session.id))
  const spanRooms = group ? group.rooms : [originRoom]
  const spanSessions = group ? group.sessions : [session]
  if (hasPendingStretchRoom(spanRooms)) return
  const firstIdx = visibleRooms.value.findIndex((r) => String(r.id) === String(spanRooms[0].id))
  const lastIdx = visibleRooms.value.findIndex((r) => String(r.id) === String(spanRooms[spanRooms.length - 1].id))
  if (firstIdx === -1 || lastIdx === -1) return

  const spanIds = new Set(spanSessions.map((s) => String(s.id)))
  if (direction === 'bottom') {
    const start = moment(session.start)
    const origEnd = moment(session.end)
    const { snapStep, minDuration, maxDuration } = getDurationStretchBounds(start, origEnd)
    const currentDuration = origEnd.diff(start, 'minutes')
    const nextDuration = Math.max(minDuration, Math.min(maxDuration, currentDuration + delta * snapStep))
    if (nextDuration === currentDuration) return
    const nextEnd = start.clone().add(nextDuration, 'minutes')
    const conflicted = findSpanConflicts(firstIdx, lastIdx, start.valueOf(), nextEnd.valueOf(), spanIds).length > 0
    if (!conflicted) {
      captureKeyboardStretchFocus('bottom', String(spanRooms[0].id), start.valueOf())
    }
    emit('stretchBreakDurationDrop', {
      session,
      spanSessions,
      start: start.format(),
      end: nextEnd.format(),
      duration: nextDuration,
      conflicted,
    })
    return
  }

  const rtl = getIsRtl()
  const idxDelta = rtl ? -delta : delta
  let newFirst = firstIdx
  let newLast = lastIdx

  if ((direction === 'left' && !rtl) || (direction === 'right' && rtl)) {
    newFirst = Math.max(0, Math.min(lastIdx, firstIdx + idxDelta))
  } else {
    newLast = Math.max(firstIdx, Math.min(visibleRooms.value.length - 1, lastIdx + idxDelta))
  }
  if (newFirst === firstIdx && newLast === lastIdx) return

  const targetSlice = visibleRooms.value.slice(newFirst, newLast + 1)
  if (hasPendingStretchRoom(targetSlice)) {
    emit('actionError', $t('Cannot stretch break: an operation is already pending for target room.'))
    return
  }

  const conflicted = findSpanConflicts(newFirst, newLast, moment(session.start).valueOf(), moment(session.end).valueOf(), spanIds).length > 0
  const payload = buildStretchDropPayload(session, spanSessions, spanRooms, newFirst, newLast, conflicted)
  if (payload.conflicted || payload.hiddenRoomGap || payload.targetRooms.length > 0 || payload.removeSessions.length > 0) {
    if (!payload.conflicted && !payload.hiddenRoomGap) {
      captureKeyboardStretchFocus(direction, String(visibleRooms.value[newFirst].id), moment(session.start).valueOf())
    }
    emit('stretchBreakDrop', payload)
  }
}

const stopDragging = (event: PointerEvent) => {
  if (stretchingBreak.value) {
    stopStretching(event)
    return
  }
  const activeDrag = dragStart.value
  try {
    if (activeDrag && props.draggedSession) {
      const distance = Math.abs(activeDrag.x - event.clientX) + Math.abs(activeDrag.y - event.clientY)
      const timeDiff = moment().diff(activeDrag.now, 'ms')
      const session = activeDrag.session

      if (distance < 6 && timeDiff < 300) {
        dragStart.value = null
        emit('editSession', session)
        return
      }
    }

    if (!props.draggedSession) return
    if (pointerRaf !== null) {
      cancelAnimationFrame(pointerRaf)
      pointerRaf = null
    }
    updateHoverSlice(event)
    if (!hoverSlice.value || !hoverSliceLegal.value) return
    const start = hoverSlice.value.time
    const end = hoverSlice.value.time.clone().add(props.draggedSession.duration, 'm')

    if (!props.draggedSession.id) {
      // Create a new session object with the correct room format
      const newSessionData: SessionDatum = {
        ...props.draggedSession,
        start: moment(start.format()),
        end: moment(end.format()),
        room: { 
          id: hoverSlice.value.room.id,
          name: hoverSlice.value.room.name
        }
      }
      
      emit('createSession', { session: newSessionData })
    } else {
      if (activeDrag?.groupIds?.size) {
        const liveState = getDragGroupState(props.draggedSession, true)
        const groupChanged =
          !liveState ||
          liveState.ids.size !== activeDrag.groupIds.size ||
          liveState.snapshotKey !== activeDrag.groupSnapshotKey ||
          Array.from(activeDrag.groupIds).some((id) => !liveState.ids.has(id))
        if (groupChanged) {
          cachedGrid = null
          hoverSlice.value = null
          emit('actionError', $t('Schedule changed while dragging. Please drag again.'))
          return
        }
      }
      const spanCount = activeDrag?.spanCount ?? 1
      const grabOffset = activeDrag?.grabRoomOffset ?? 0
      const startRoomIdx = hoverSlice.value.roomIndex - grabOffset
      const targetRooms = spanCount > 1
        ? visibleRooms.value.slice(startRoomIdx, startRoomIdx + spanCount)
        : [hoverSlice.value.room]
      emit('rescheduleSession', {
        session: props.draggedSession,
        start: start.format(),
        end: end.format(),
        room: targetRooms[0] ?? hoverSlice.value.room,
        rooms: targetRooms,
      })
    }
    cachedGrid = null
    hoverSlice.value = null
  } finally {
    dragStart.value = null
  }
}

const expandTimeslice = (slice: Timeslice) => {
  cachedGrid = null
  const index = visibleTimeslices.value.indexOf(slice)
  if (index + 1 >= visibleTimeslices.value.length) {
    const minimumSliceMins = props.timeDensityMinutes || 30
    expandedTimes.value.push(slice.date.clone().add(Math.min(5, minimumSliceMins), 'm'))
  } else {
    const end = visibleTimeslices.value[index + 1].date.clone()
    const minimumSliceMins = props.timeDensityMinutes || 30
    const interval = end.diff(slice.date, 'minutes') <= minimumSliceMins ? Math.min(5, minimumSliceMins) : minimumSliceMins
    const time = slice.date.clone().add(interval, 'm')
    while (time.isBefore(end)) {
      expandedTimes.value.push(time.clone())
      time.add(interval, 'm')
    }
  }
  expandedTimes.value = [...new Set(expandedTimes.value.map(d => d.valueOf()))].map(v => moment(v))
}

const rememberCachedScroll = () => {
  const parent = scrollParent.value
  cachedScrollTop = parent?.scrollTop ?? 0
  cachedScrollLeft = parent?.scrollLeft ?? 0
}

const syncCachedGridToScroll = () => {
  if (!cachedGrid) return
  const parent = scrollParent.value
  if (!parent) {
    cachedGrid = null
    return
  }
  const dy = cachedScrollTop - parent.scrollTop
  const dx = cachedScrollLeft - parent.scrollLeft
  if (dx === 0 && dy === 0) return
  for (const room of cachedGrid.rooms) {
    room.left += dx
    room.right += dx
  }
  for (const slice of cachedGrid.slices) {
    slice.top += dy
    slice.bottom += dy
  }
  cachedScrollTop = parent.scrollTop
  cachedScrollLeft = parent.scrollLeft
}

const getTimeAndRoomFromPoint = (clientX: number, clientY: number) => {
  if (!rootEl.value || !grid.value || props.isUnassigning) return null

  if (!cachedGrid) {
    const roomEls = rootEl.value.querySelectorAll('.grid > .room')
    const rooms: CachedRoom[] = []
    for (let i = 1; i < roomEls.length; i++) {
      const rect = roomEls[i].getBoundingClientRect()
      if (i - 1 < visibleRooms.value.length) {
        rooms.push({
          left: rect.left,
          right: rect.right,
          room: visibleRooms.value[i - 1],
          roomIndex: i - 1,
        })
      }
    }
    const timesliceEls = rootEl.value.querySelectorAll('.grid > .timeslice')
    const slices: CachedSlice[] = []
    for (let i = 0; i < timesliceEls.length; i++) {
      const el = timesliceEls[i] as HTMLElement
      if (!el.dataset.slice || !el.dataset.name) continue
      const rect = el.getBoundingClientRect()
      const nextRect = timesliceEls[i + 1]?.getBoundingClientRect()
      slices.push({
        top: rect.top,
        bottom: nextRect ? nextRect.top : rect.bottom,
        time: moment(el.dataset.slice),
        name: el.dataset.name,
      })
    }
    if (!rooms.length || !slices.length) return null
    cachedGrid = { rooms, slices }
    rememberCachedScroll()
  } else {
    syncCachedGridToScroll()
  }

  const room = cachedGrid.rooms.find((r) => clientX >= r.left && clientX < r.right)
  if (!room) return null

  const slice = cachedGrid.slices.find((s) => clientY >= s.top && clientY < s.bottom)
  if (!slice) return null

  return { time: slice.time, name: slice.name, room: room.room, roomIndex: room.roomIndex }
}

let lastPlacementTime = 0

const tryPlaceSessionAtPoint = (clientX: number, clientY: number): boolean => {
  if (!props.draggedSession) return false
  const now = Date.now()
  if (now - lastPlacementTime < 100) return false // prevent duplicate triggers
  lastPlacementTime = now

  const slot = getTimeAndRoomFromPoint(clientX, clientY)
  if (!slot || !slot.room || !slot.time) return false

  const start = slot.time
  const end = slot.time.clone().add(props.draggedSession.duration, 'm')

  if (!props.draggedSession.id) {
    emit('createSession', {
      session: {
        ...props.draggedSession,
        start: moment(start.format()),
        end: moment(end.format()),
        room: {
          id: slot.room.id,
          name: slot.room.name
        }
      }
    })
  } else {
    emit('rescheduleSession', {
      session: props.draggedSession,
      start: start.format(),
      end: end.format(),
      room: slot.room,
    })
  }
  hoverSlice.value = null
  return true
}

const onGridClick = (event: MouseEvent) => {
  if (!props.draggedSession) return
  const target = event.target as HTMLElement
  if (target && target.closest('.c-linear-schedule-session:not(.clone)')) {
    return
  }
  tryPlaceSessionAtPoint(event.clientX, event.clientY)
}

const layoutPreview = (slot: HoverSlice | null) => {
  if (!slot?.time) {
    previewStyle.value = {}
    return
  }
  const end = slot.time.clone().add(slot.duration, 'minutes')
  const spanCount = dragStart.value?.spanCount ?? 1
  const grabOffset = dragStart.value?.grabRoomOffset ?? 0
  const maxStart = Math.max(0, visibleRooms.value.length - spanCount)
  const startRoomIdx = Math.max(0, Math.min(maxStart, slot.roomIndex - grabOffset))
  let colStart = startRoomIdx + 2
  let colEnd = colStart + spanCount
  if (props.allowOverlap) {
    const layout = shiftColumnLayout.value.get(slot.room.id)
    if (layout) {
      colStart = layout.colStart
      colEnd = colStart + 1
    }
  }
  previewStyle.value = {
    'grid-row': gridRowSpan(slot.time, end),
    'grid-column': `${colStart} / ${colEnd}`,
  }
}

const updateHoverSlice = (e: PointerEvent) => {
  dragPointerY = e.clientY
  if (!props.draggedSession || props.isUnassigning) {
    if (hoverSlice.value) hoverSlice.value = null
    return
  }

  if (!dragScrollTimer.value) {
    dragScrollTimer.value = setInterval(dragOnScroll, 100)
  }

  const cacheWasCold = !cachedGrid
  const slot = getTimeAndRoomFromPoint(e.clientX, e.clientY)
  if (!slot) {
    if (hoverSlice.value) hoverSlice.value = null
    return
  }

  const sameCell = !!hoverSlice.value
    && hoverSlice.value.room?.id === slot.room.id
    && hoverSlice.value.time.valueOf() === slot.time.valueOf()
  if (sameCell && !cacheWasCold) return

  if (!sameCell) {
    hoverSlice.value = {
      time: slot.time,
      name: slot.name,
      roomIndex: slot.roomIndex,
      room: slot.room,
      duration: props.draggedSession.duration,
    }
  }
  layoutPreview(hoverSlice.value)
}

let pointerRaf: number | null = null
let lastPointerEvent: PointerEvent | null = null
const scheduleHoverUpdate = () => {
  if (!props.draggedSession || !lastPointerEvent || pointerRaf !== null) return
  pointerRaf = requestAnimationFrame(() => {
    pointerRaf = null
    if (props.draggedSession && lastPointerEvent) updateHoverSlice(lastPointerEvent)
  })
}
const onDocPointerMove = (e: PointerEvent) => {
  if (stretchingBreak.value && e.pointerId === stretchingBreak.value.pointerId) {
    if (stretchingBreak.value.direction === 'bottom') {
      updateStretchDuration(e.clientY)
    } else {
      updateStretchRoom(e.clientX, e.clientY)
    }
    return
  }
  if (props.draggedSession && e.isPrimary) {
    lastPointerEvent = e
    scheduleHoverUpdate()
  }
}

const warningsFor = (session: SessionDatum): { message: string }[] => {
  if (!session.code) return NO_WARNINGS
  return props.warnings[session.code] ?? NO_WARNINGS
}

const availabilityKey = (availability: Availability): string => {
  return `${availability.room.id}-${availability.start.valueOf()}-${availability.end.valueOf()}`
}

const getOverlapGroup = (session: SessionDatum | Availability): { index: number; total: number } => {
  if (!session.room || !session.start || !session.end) return { index: 0, total: 1 }
  if (!('id' in session)) return { index: 0, total: 1 }

  const overlapping = visibleSessions.value.filter(s => {
    if (s.id === (session as SessionDatum).id) return true
    if (!s.room || !s.start || !s.end) return false
    if (s.room.id !== session.room.id) return false
    return s.start.isBefore(session.end) && s.end.isAfter(session.start)
  })

  return { index: 0, total: overlapping.length }
}

const getSessionStyle = (session: SessionDatum | Availability): Record<string, string | number> => {
  if (!session.room || !session.start || !session.end) return {}
  const roomIndex = visibleRooms.value.indexOf(session.room)
  const style: Record<string, string | number> = {
    'grid-row': gridRowSpan(session.start, session.end),
  }

  if (props.allowOverlap) {
    const { total } = getOverlapGroup(session)
    if (total > 1 && 'id' in session) {
      const roomLayout = shiftColumnLayout.value.get(session.room.id)
      if (roomLayout && roomLayout.colSpan > 1) {
        const track = shiftTrackMap.value.get((session as any).id)
        if (track != null) {
          const subCol = roomLayout.colStart + track
          style['grid-column'] = `${subCol} / ${subCol + 1}`
          return style
        }
      }
    }
    const layout = shiftColumnLayout.value.get(session.room.id)
    if (layout) {
      style['grid-column'] = !('id' in session)
        ? `${layout.colStart} / ${layout.colStart + layout.colSpan}`
        : layout.colStart.toString()
      return style
    }
    if (roomIndex > -1) {
      const col = roomIndex + 2
      style['grid-column'] = `${col} / ${col + 1}`
    }
    return style
  }

  if (roomIndex > -1) {
    const col = roomIndex + 2
    style['grid-column'] = `${col} / ${col + 1}`
  }
  return style
}


const getRoomHeaderStyle = (room: { id: number | string }, fallbackIndex: number): Record<string, string> => {
  if (!props.allowOverlap) {
    return { 'grid-area': `1 / ${fallbackIndex + 2} / auto / auto` }
  }
  const roomLayout = shiftColumnLayout.value.get(room.id)
  if (!roomLayout) return { 'grid-area': `1 / ${fallbackIndex + 2} / auto / auto` }
  return {
    'grid-row': '1 / auto',
    'grid-column': `${roomLayout.colStart} / ${roomLayout.colStart + roomLayout.colSpan}`,
  }
}

const sessionStyles = computed(() => {
  const map = new Map<number | string, Record<string, string | number>>()
  const anchorIndex = stretchAnchorRoomIndex.value
  const targetIndex = stretchTargetRoomIndex.value
  const activeStretch = stretchingBreak.value
  const isStretchingRooms =
    activeStretch &&
    activeStretch.direction !== 'bottom' &&
    anchorIndex !== -1 &&
    targetIndex !== -1
  const isStretchingDuration =
    activeStretch &&
    activeStretch.direction === 'bottom' &&
    stretchTargetEnd.value !== null &&
    Boolean(activeStretch.session.start)
  const anchorCol = anchorIndex + 2
  const targetCol = targetIndex + 2
  const stretchColStart = Math.min(anchorCol, targetCol)
  const stretchColEnd = Math.max(anchorCol, targetCol) + 1

  for (const session of breakGrouping.value.renderedSessions) {
    const base = getSessionStyle(session)
    const group = breakGrouping.value.groupByLeadId.get(String(session.id))
    const colStyle = group && group.rooms.length > 1
      ? `${group.startRoomIndex + 2} / ${group.endRoomIndex + 3}`
      : base['grid-column']

    if (activeStretch && String(session.id) === String(activeStretch.session.id)) {
      if (isStretchingRooms) {
        map.set(session.id, {
          ...base,
          'grid-column': `${stretchColStart} / ${stretchColEnd}`,
          'z-index': 50,
        })
        continue
      }
      if (isStretchingDuration && stretchTargetEnd.value && activeStretch.session.start) {
        const heightPx = getDurationStretchHeightPx(moment(activeStretch.session.start), stretchTargetEnd.value)
        map.set(session.id, {
          ...base,
          ...(colStyle ? { 'grid-column': colStyle } : {}),
          position: 'absolute',
          top: 0,
          left: 0,
          right: 0,
          'min-height': 0,
          height: `${heightPx}px`,
          'z-index': 50,
        })
        continue
      }
    }

    if (group && group.rooms.length > 1) {
      map.set(session.id, {
        ...base,
        'grid-column': `${group.startRoomIndex + 2} / ${group.endRoomIndex + 3}`,
      })
    } else {
      map.set(session.id, base)
    }
  }
  return map
})

const availabilityStyles = computed(() => {
  const map = new Map<string, Record<string, string | number>>()
  for (const availability of visibleAvailabilities.value) {
    map.set(availabilityKey(availability), getSessionStyle(availability))
  }
  return map
})

const roomHeaderStyles = computed(() => {
  const map = new Map<string, Record<string, string>>()
  visibleRooms.value.forEach((room, index) => {
    map.set(String(room.id), getRoomHeaderStyle(room, index))
  })
  return map
})

let isScrollDayUpdate = false

const getStickyHeaderClearance = (): number => {
  const roomEl = rootEl.value?.querySelector('.room')
  const controlsEl = rootEl.value?.parentElement?.querySelector('.schedule-controls')
  return (roomEl?.getBoundingClientRect().height || 52) + (controlsEl?.getBoundingClientRect().height || 48)
}

const scrollToDayStart = (day: Moment | null) => {
  if (!day) return
  const dayStr = day.format('YYYY-MM-DD')
  const el = timesliceRefs.value.find((el) => {
    if (!el.dataset?.slice || !el.classList.contains('datebreak')) return false
    return moment.parseZone(el.dataset.slice).format('YYYY-MM-DD') === dayStr
  })
  if (!el || !scrollParent.value) return
  const clearance = getStickyHeaderClearance()
  const rect = el.getBoundingClientRect()
  const parentRect = scrollParent.value.getBoundingClientRect()
  const delta = rect.top - parentRect.top - clearance
  scrollParent.value.scrollTop += delta
  scrolledDay.value = day
}

const onScroll = () => {
  syncCachedGridToScroll()
  scheduleHoverUpdate()
}

const scrollBy = (offset: number) => {
  if (!scrollParent.value || offset === 0) return
  scrollParent.value.scrollTop += offset
}

const dragOnScroll = () => {
  if (!props.draggedSession) {
    if (dragScrollTimer.value) {
      clearInterval(dragScrollTimer.value)
      dragScrollTimer.value = null
    }
    return
  }

  if (!dragStart.value) return

  const yPos = dragPointerY - staticOffsetTop.value
  const parentHeight = scrollParent.value?.clientHeight ?? 0

  if (yPos < 160) {
    scrollBy(yPos < 90 ? -200 : -75)
  } else if (yPos > parentHeight - 100) {
    scrollBy(yPos > parentHeight - 40 ? 200 : 75)
  }
}

const onIntersect = (entries: IntersectionObserverEntry[]) => {
  const intersecting = entries.filter((entry) => entry.isIntersecting)
  if (!intersecting.length) return
  const entry = intersecting
    .slice()
    .sort((a, b) => a.boundingClientRect.top - b.boundingClientRect.top)[0]
  if (!entry) return
  const dayStr = (entry.target as HTMLElement).dataset?.slice
  if (!dayStr) return
  const day = moment.parseZone(dayStr).startOf('day')
  if (scrolledDay.value && day.isSame(scrolledDay.value, 'day')) return
  scrolledDay.value = day
  // Only update the active day indicator — don't trigger a scroll jump.
  // scrollToDayStart is only called from toolbar clicks.
  isScrollDayUpdate = true
  emit('changeDay', day)
}

watch(() => props.currentDay, (day) => {
  // Only scroll when triggered by toolbar click, not by scroll-based observer
  if (isScrollDayUpdate) {
    isScrollDayUpdate = false
    return
  }
  scrollToDayStart(day)
})

onMounted(async () => {
  await nextTick()

  refreshGridOffset()
  observeElementResize(rootEl.value)
  const layoutRoot = rootEl.value?.closest('#page-content') ?? rootEl.value?.closest('.pretalx-schedule')
  if (layoutRoot instanceof HTMLElement && layoutRoot !== rootEl.value) {
    observeElementResize(layoutRoot)
  }
  windowResizeListener = () => {
    cachedGrid = null
    scheduleRefreshGridOffset()
  }
  window.addEventListener('resize', windowResizeListener)

  // Listen on document level so touch drags (where pointer is captured elsewhere) work
  document.addEventListener('pointermove', onDocPointerMove)
  window.addEventListener('pointerup', stopStretching)
  window.addEventListener('pointercancel', cancelStretching)

  observer = new IntersectionObserver(onIntersect, {
    root: scrollParent.value,
    rootMargin: '-45% 0px',
  })

  timesliceRefs.value.forEach(el => {
    if (!el.dataset?.slice || !el.classList.contains('datebreak')) return
    observer?.observe(el)
  })
  scrollParent.value?.addEventListener('scroll', onScroll, { passive: true })
})

onUnmounted(() => {
  timesliceRefs.value = []
  document.removeEventListener('pointermove', onDocPointerMove)
  window.removeEventListener('pointerup', stopStretching)
  window.removeEventListener('pointercancel', cancelStretching)
  scrollParent.value?.removeEventListener('scroll', onScroll)
  if (pointerRaf !== null) {
    cancelAnimationFrame(pointerRaf)
    pointerRaf = null
  }
  cachedGrid = null
  if (gridOffsetFrame !== null) {
    cancelAnimationFrame(gridOffsetFrame)
    gridOffsetFrame = null
  }
  layoutObservers.forEach((resizeObserver) => resizeObserver.disconnect())
  layoutObservers.length = 0
  if (windowResizeListener) {
    window.removeEventListener('resize', windowResizeListener)
    windowResizeListener = null
  }
  if (observer) {
    observer.disconnect()
    observer = null
  }

  if (dragScrollTimer.value) {
    clearInterval(dragScrollTimer.value)
    dragScrollTimer.value = null
  }
})
</script>

<style lang="stylus">
.c-grid-schedule
	position: relative
	flex: auto
	min-height: auto
	display: flex
	flex-direction: column
	.grid
		display: grid
		grid-template-columns: 78px repeat(var(--total-rooms), minmax(300px, 1fr)) auto
		@media (max-width: 767px)
			grid-template-columns: 78px repeat(var(--total-rooms), minmax(260px, 1fr)) auto
		position: relative
		min-width: min-content
		min-height: auto
		> .placing-preview-slot
			position: absolute
			top: 8px
			right: 8px
			bottom: 8px
			left: 8px
			z-index: 30
			margin: 0
			min-width: 0
			min-height: 0
			pointer-events: none
			.c-linear-schedule-session
				width: 100%
				height: 100%
				margin: 0
				min-width: 0
				min-height: 0
				opacity: 0.88
				pointer-events: none
				box-shadow: 0 8px 24px rgba(0, 0, 0, 0.18), 0 2px 6px rgba(0, 0, 0, 0.08)
				border-radius: 6px
		&.is-stretching-break
			cursor: ew-resize
			.c-linear-schedule-session
				cursor: ew-resize
		&.is-stretching-duration
			cursor: ns-resize
			.c-linear-schedule-session
				cursor: ns-resize
		&.illegal-hover
			cursor: not-allowed
			.c-linear-schedule-session
				cursor: not-allowed
		&.illegal-stretch
			cursor: not-allowed
			.c-linear-schedule-session
				cursor: not-allowed
		.stretch-conflict-indicator
			z-index: 100
			display: flex
			align-items: center
			justify-content: center
			background: rgba(239, 68, 68, 0.35)
			border: 2px dashed #dc2626
			border-radius: 6px
			color: #dc2626
			font-size: 26px
			pointer-events: none
		&.is-dragging
			.c-linear-schedule-session
				transition: none
				pointer-events: none
		> .room
			position: sticky
			top: calc(36px)
			display: flex
			justify-content: center
			align-items: center
			font-size: 13px
			font-weight: 600
			background-color: $clr-white
			border-bottom: 1px solid $clr-dividers-light
			z-index: 40
			min-width: 300px
			box-sizing: border-box
			padding: 6px 10px
			@media (max-width: 767px)
				min-width: 260px
			&:first-child
				left: 0
				top: calc(36px)
				z-index: 45
				min-width: 78px
				width: 78px
				padding: 0
				background-color: $clr-white

			.room-name
				overflow: hidden
				text-overflow: ellipsis
				white-space: nowrap
				min-width: 0
				padding: 0 4px

			.hide-room
				color: $clr-secondary-text-light
				font-size: 14px
				margin-inline-start: 16px
				cursor: pointer
				padding: 4px 8px
				border-radius: 4px

				&:hover
					background-color: $clr-grey-200

		> .c-linear-schedule-session
			min-width: 0
			min-height: 80px
			margin: 4px 8px
			z-index: 10
			transition: padding 0.2s ease, font-size 0.2s ease
			&.short-session
				align-self: start
				min-height: 26px
				margin: 4px 8px
				.time-box
					width: auto
					min-width: 72px
					padding: 2px 10px
					flex-direction: row
					align-items: center
					justify-content: center
					gap: 4px
					.start
						flex-direction: row
						align-items: baseline
						justify-content: center
						align-self: center
						gap: 4px
						width: auto
						margin-bottom: 0
						line-height: 1.2
						.clock
							flex-direction: row
							align-items: baseline
							gap: 3px
							max-width: none
						.time
							font-size: 13px
							line-height: 1.2
						.ampm
							font-size: 10px
							line-height: 1.2
							margin-top: 0
						.duration
							font-size: 11px
							line-height: 1.2
							margin-top: 0
					> .duration
						font-size: 11px
						line-height: 1.2
						margin-top: 0
				.info
					padding: 2px 8px
					flex-direction: row
					align-items: center
					gap: 8px
					min-height: 0
					overflow: hidden
					.title
						font-size: 13px
						line-height: 1.2
						margin-bottom: 0
						display: block
						white-space: nowrap
						overflow: hidden
						text-overflow: ellipsis
						flex: 0 1 auto
					.session-type
						margin-bottom: 0
						flex-shrink: 0
					.speakers
						font-size: 12px
						display: block
						white-space: nowrap
						overflow: hidden
						text-overflow: ellipsis
						flex: 0 1 auto
					.bottom-info
						flex: 0 1 auto
						align-items: center
				&.isbreak .info .title
					font-size: 13px
				.unschedule-btn
					top: 50%
					transform: translateY(-50%)
				&:has(.unschedule-btn) .info
					padding-right: 28px
				&:hover .info .title
					white-space: nowrap
	&.fine-steps
		.timeslice
			padding: 0 4px
			font-size: 11px
			line-height: 1.15
			.timeslice-label
				padding: 0 2px
	.timeslice
		color: $clr-secondary-text-light
		padding: 0 6px
		overflow: visible
		white-space: nowrap
		position: sticky
		left: 0
		width: 78px
		min-width: 78px
		max-width: 78px
		box-sizing: border-box
		text-align: center
		background-color: $clr-grey-50
		border-top: 1px solid $clr-dividers-light
		z-index: 25
		transition: padding 0.2s ease, font-size 0.2s ease
		.timeslice-label
			display: inline-block
			position: relative
			top: 0
			transform: translateY(-50%)
			background-color: $clr-grey-50
			padding: 0 4px
			line-height: 1.2
		&.sub-slice
			padding: 0
			border-top: none
			pointer-events: none
		.expand
			display: none
		&.datebreak
			font-weight: 600
			border-top: 3px solid $clr-dividers-light
			white-space: pre
			display: flex
			flex-direction: column
			justify-content: center
			align-items: center
			overflow: hidden
			line-height: 1.3
			padding: 4px 4px 10px 4px
			.timeslice-label
				position: static
				transform: none
				background-color: transparent
				padding: 0
				line-height: 1.3
		&.expandable:hover
			background-color: $clr-grey-200
			cursor: pointer
			.timeslice-label
				background-color: $clr-grey-200
			.expand
				display: block
				width: 20px
				margin: 4px auto
				path
					fill: $clr-grey-500

	// Density: compact
	&.density-compact
		.timeslice
			padding: 0 4px
			font-size: 12px
			&.sub-slice
				padding: 0
			&.datebreak
				padding: 4px 4px 8px 4px
		.grid > .c-linear-schedule-session
			margin: 3px 3px
			min-height: 48px
			font-size: 12px
			&.short-session
				min-height: 20px
				margin: 3px 3px
				.time-box
					width: auto
					min-width: 56px
					padding: 1px 6px
					.start
						.time
							font-size: 12px
						.ampm
							font-size: 9px
						.duration
							font-size: 10px
					> .duration
						font-size: 10px
				.info
					padding: 1px 6px
				.info .title,
				&.isbreak .info .title
					font-size: 12px
				.break-stretch-handle:not(.handle-bottom) .break-stretch-indicator
					height: 10px
			&:not(.short-session)
				.time-box
					width: 50px
					padding: 4px 4px 2px 4px
					.start
						font-size: 13px
						margin-bottom: 4px
						.duration
							font-size: 11px
				.info
					padding: 4px 6px
					.title
						font-size: 13px
						margin-bottom: 2px
					.session-type
						font-size: 10px
						margin-bottom: 2px
					.speakers
						font-size: 11px
					.bottom-info
						.track
							font-size: 10px
		.grid > .room
			font-size: 14px
			padding: 4px

	// Density: comfortable
	&.density-comfortable
		.timeslice
			padding: 0 8px
			font-size: 15px
			&.sub-slice
				padding: 0
			&.datebreak
				padding: 6px 6px 12px 6px
		.grid > .c-linear-schedule-session
			margin: 6px 9px
			min-height: 110px
			font-size: 15px
			&.short-session
				min-height: 30px
				margin: 6px 9px
				.time-box
					width: auto
					min-width: 78px
					padding: 2px 10px
					.start
						.time
							font-size: 14px
						.ampm
							font-size: 11px
						.duration
							font-size: 12px
					> .duration
						font-size: 12px
				.info
					padding: 2px 10px
				.info .title,
				&.isbreak .info .title
					font-size: 15px
			&:not(.short-session)
				.time-box
					width: 72px
					padding: 14px 10px 8px 10px
					.start
						font-size: 18px
						margin-bottom: 10px
						.duration
							font-size: 14px
				.info
					padding: 12px
					.title
						font-size: 18px
						margin-bottom: 4px
					.session-type
						font-size: 12px
						margin-bottom: 4px
					.speakers
						font-size: 14px
					.bottom-info
						.track
							font-size: 13px
		.grid > .room
			font-size: 20px
			padding: 12px

	.grid > .timeseparator
		height: 1px
		background-color: $clr-dividers-light
		position: relative
		z-index: 0
		pointer-events: none
		align-self: start
		&.datebreak
			height: 3px

.availability
	background-color: white
	pointer-events: none
	&.active
		background-color: rgba(56, 158, 119, 0.1)
#hidden-rooms
	position: fixed
	z-index: 500
	bottom: 16px
	right: 16px
	min-width: 220px
	max-width: 300px
	background-color: $clr-white
	border: 1px solid #e2e8f0
	border-radius: 8px
	box-shadow: 0 4px 16px rgba(0, 0, 0, 0.12)
	overflow: hidden
	font-size: 13px

	.hidden-rooms-header
		display: flex
		align-items: center
		gap: 6px
		padding: 8px 12px
		background-color: #f8fafc
		border-bottom: 1px solid #e2e8f0
		color: #334155
		font-weight: 600
		font-size: 13px
		.fa-eye-slash
			color: #64748b
			font-size: 12px
		.hidden-rooms-title
			flex: 1
		.hidden-rooms-badge
			background-color: #e2e8f0
			color: #475569
			font-size: 11px
			font-weight: 700
			padding: 2px 6px
			border-radius: 10px

	.room-list
		padding: 4px
		max-height: 200px
		overflow-y: auto

	.room-entry
		display: flex
		justify-content: space-between
		align-items: center
		padding: 6px 10px
		border-radius: 6px
		cursor: pointer
		transition: background-color 0.15s ease
		color: #1e293b
		font-size: 12px
		font-weight: 500
		&:hover
			background-color: #f1f5f9
			.show-room-btn
				color: var(--color-primary, #2185d0)
		.room-name
			flex: 1
			overflow: hidden
			text-overflow: ellipsis
			white-space: nowrap
			padding-right: 8px
		.show-room-btn
			display: flex
			align-items: center
			justify-content: center
			width: 24px
			height: 24px
			padding: 0
			border: none
			background: transparent
			color: #64748b
			cursor: pointer
			border-radius: 4px
			transition: all 0.15s ease
			&:hover
				background-color: #e2e8f0
				color: var(--color-primary, #2185d0)
			.fa
				font-size: 12px

html[dir="rtl"],
html.rtl
	.c-grid-schedule
		.grid > .room:first-child
			right: 0
			left: auto
			border-left: 1px solid $clr-dividers-light
			border-right: none
		.timeslice
			right: 0
			left: auto
			border-left: 1px solid $clr-dividers-light
			border-right: none
		.grid > .c-linear-schedule-session.short-session:has(.unschedule-btn) .info
			padding-right: 8px
			padding-left: 28px
	#hidden-rooms
		left: 16px
		right: auto
</style>
