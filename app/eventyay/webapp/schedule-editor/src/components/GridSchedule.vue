<template lang="pug">
.c-grid-schedule(ref="rootEl", :class="['density-' + density, timeDensityMinutes <= 10 ? 'fine-steps' : '']")
	.grid(ref="grid", :style="gridStyle", :class="gridClasses", @click="onGridClick($event)", @pointerup="stopDragging($event)")
		template(v-for="slice of visibleTimeslices", :key="slice.name")
			.timeslice(:ref="setTimesliceRef", :class="[slice.classes, slice.isExpanded && !slice.isMainStep ? 'expanded-substep' : '']", :data-slice="slice.iso", :data-name="slice.name", :style="slice.style", @click="slice.isMainStep && expandTimeslice(slice)") {{ (slice.isMainStep || slice.isExpanded) ? slice.label : '' }}
				svg(viewBox="0 0 10 10", v-if="slice.isMainStep && slice.classes && slice.classes.expandable").expand
					path(d="M 0 4 L 5 0 L 10 4 z")
					path(d="M 0 6 L 5 10 L 10 6 z")
			.timeseparator(v-if="slice.isMainStep || slice.isExpanded", :class="[slice.classes, slice.isExpanded && !slice.isMainStep ? 'expanded-substep' : '']", :style="slice.separatorStyle")
		.room(:style="cornerRoomStyle")
		.room(v-for="room of visibleRooms", :key="room.id", :style="roomHeaderStyles.get(String(room.id))")
			span.room-name(:title="getLocalizedString(room.name)") {{ getLocalizedString(room.name) }}
			.hide-room.no-print(v-if="visibleRooms.length > 1", @click="hiddenRooms = rooms.filter(r => hiddenRooms.includes(r) || r === room)")
				i.fa.fa-eye-slash
		.placing-preview-slot(v-show="(draggedSession && hoverSlice) || stretchPreview", :class="{ 'is-stretch-preview': !!stretchPreview, 'is-duration-stretch': !!stretchPreview?.isDuration }", :style="previewStyle")
			session.placing-preview(
				v-if="previewSession",
				:session="previewSession",
				:isDragClone="true",
				:overrideStart="previewStartTime",
				:overrideEnd="previewEndTime"
			)
		template(v-for="session of displayedSessions", :key="session.id")
			session(
				v-if="hasValidPosition(session)"
				:data-session-id="session.id"
				:session="session",
				:warnings="warningsFor(session)",
				:isDragged="Boolean((draggedSession && (session.id === draggedSession.id || draggedGroupIds.has(String(session.id)))) || (stretchPreview && stretchPreview.session.id === session.id))",
				:style="sessionStyles.get(session.id)",
				:showRoom="false",
				v-bind="talkSessionBindings",
				@startDragging="startDragging($event)",
				@startStretch="startStretch($event)",
				@stepStretch="stepStretch($event)",
				@editSession="onEditSession($event)",
				@deleteSession="emit('deleteSession', $event)",
				@assignMembers="emit('assignMembers', $event)",
				v-on="talkSessionListeners",
			)
		.stretch-conflict-indicator(v-for="(conflictStyle, conflictIdx) of conflictIndicatorStyles", :key="conflictIdx", :style="conflictStyle")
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
import { getLocalizedString, findRoomIndex } from '~/utils'
import { translate as $t } from '~/lib/i18n'

interface EditorBreakGroup<TSession, TRoom> {
  head: TSession
  sessions: TSession[]
  rooms: TRoom[]
  startIndex: number
  endIndex: number
}

function canonicalTitleKey(title: string | Record<string, string> | null | undefined): string {
  if (typeof title === 'string') return title ? `s:${title}` : ''
  if (!title || typeof title !== 'object') return ''
  const entries = Object.entries(title)
    .filter(([, value]) => value !== undefined && value !== null && value !== '')
    .sort(([a], [b]) => a.localeCompare(b))
  return entries.length ? `o:${JSON.stringify(entries)}` : ''
}

function areRoomsContiguous(targetRooms: readonly unknown[], fullRooms: readonly unknown[]): boolean {
  if (!targetRooms.length || !fullRooms.length) return false
  let prevIndex = -1
  for (let i = 0; i < targetRooms.length; i++) {
    const idx = findRoomIndex(targetRooms[i], fullRooms)
    if (idx < 0 || (i > 0 && idx !== prevIndex + 1)) return false
    prevIndex = idx
  }
  return true
}

function groupEditorBreaks<
  TSession extends { id: number | string; code?: string | null; title?: string | Record<string, string>; start?: Moment; end?: Moment; room?: unknown },
  TRoom
>({ sessions, visibleRooms, fullRooms, allowOverlap = false }: {
  sessions: TSession[]
  visibleRooms: TRoom[]
  fullRooms: TRoom[]
  allowOverlap?: boolean
}) {
  const breakGroupsByHeadId = new Map<string, EditorBreakGroup<TSession, TRoom>>()
  if (allowOverlap || !sessions.length || !visibleRooms.length) {
    return { visibleSessions: sessions, breakGroupsByHeadId }
  }
  const allRooms = fullRooms.length ? fullRooms : visibleRooms
  const buckets = new Map<string, { session: TSession; index: number; visibleIndex: number; fullIndex: number }[]>()

  sessions.forEach((session, index) => {
    if (!session || session.code || !session.room || !session.start?.isValid() || !session.end?.isValid()) return
    const visibleIndex = findRoomIndex(session.room, visibleRooms)
    if (visibleIndex < 0) return
    const key = `${session.start.valueOf()}|${session.end.valueOf()}|${canonicalTitleKey(session.title)}`
    const entry = { session, index, visibleIndex, fullIndex: findRoomIndex(session.room, allRooms) }
    const bucket = buckets.get(key)
    if (bucket) bucket.push(entry)
    else buckets.set(key, [entry])
  })

  const hiddenIndices = new Set<number>()
  for (const bucket of buckets.values()) {
    bucket.sort((a, b) => (a.visibleIndex - b.visibleIndex) || (a.index - b.index))
    let run = [bucket[0]]
    const flushRun = () => {
      const first = run[0]
      const last = run[run.length - 1]
      breakGroupsByHeadId.set(String(first.session.id), {
        head: first.session,
        sessions: run.map((item) => item.session),
        rooms: run.map((item) => item.session.room as TRoom),
        startIndex: first.visibleIndex,
        endIndex: last.visibleIndex,
      })
      for (let i = 1; i < run.length; i++) hiddenIndices.add(run[i].index)
    }
    for (let i = 1; i < bucket.length; i++) {
      const prev = run[run.length - 1]
      const curr = bucket[i]
      if (curr.visibleIndex === prev.visibleIndex + 1 && prev.fullIndex > -1 && curr.fullIndex === prev.fullIndex + 1) {
        run.push(curr)
      } else {
        flushRun()
        run = [curr]
      }
    }
    flushRun()
  }

  return {
    visibleSessions: hiddenIndices.size ? sessions.filter((_, index) => !hiddenIndices.has(index)) : sessions,
    breakGroupsByHeadId,
  }
}

function resolveDraggedBreakTargets<TRoom>({ visibleRooms, fullRooms, hoverRoomIndex, grabOffset = 0, spanCount = 1 }: {
  visibleRooms: TRoom[]
  fullRooms: TRoom[]
  hoverRoomIndex: number
  grabOffset?: number
  spanCount?: number
}) {
  if (!visibleRooms.length || hoverRoomIndex < 0 || spanCount < 1) {
    return { targetRooms: [] as TRoom[], startIndex: -1, endIndex: -1, validContiguous: false }
  }
  const clampedOffset = Math.max(0, Math.min(spanCount - 1, grabOffset))
  const startIndex = hoverRoomIndex - clampedOffset
  const endIndex = startIndex + spanCount - 1
  if (startIndex < 0 || endIndex >= visibleRooms.length) {
    return { targetRooms: [] as TRoom[], startIndex, endIndex, validContiguous: false }
  }
  const targetRooms = visibleRooms.slice(startIndex, endIndex + 1)
  return { targetRooms, startIndex, endIndex, validContiguous: areRoomsContiguous(targetRooms, fullRooms) }
}

function hasRoomOverlap({ targetRooms, startMs, endMs, excludeIds, sessionsByRoom }: {
  targetRooms: readonly ({ id: number | string } | number | string)[]
  startMs: number
  endMs: number
  excludeIds?: Set<string>
  sessionsByRoom: Map<string, { id: number | string; start: number; end: number }[]>
}) {
  for (const room of targetRooms) {
    const roomId = typeof room === 'object' && room !== null ? room.id : room
    const list = sessionsByRoom.get(String(roomId))
    if (!list) continue
    for (const entry of list) {
      if (excludeIds?.has(String(entry.id))) continue
      if (entry.start < endMs && entry.end > startMs) return true
    }
  }
  return false
}

function computeSliceRowHeight({ stepMinutes, sliceMinutes, baseRowHeightPx, isDatebreak = false }: {
  stepMinutes: number
  sliceMinutes: number
  baseRowHeightPx: number
  isDatebreak?: boolean
}): number {
  const step = stepMinutes > 0 ? stepMinutes : 30
  const raw = sliceMinutes > 0 && sliceMinutes < step
    ? Math.round(baseRowHeightPx * (sliceMinutes / step))
    : baseRowHeightPx
  return isDatebreak ? Math.max(raw, 52) : Math.max(1, raw)
}

function isRtlLayout(): boolean {
  if (typeof document === 'undefined') return false
  return document.documentElement.dir === 'rtl' || document.documentElement.classList.contains('rtl')
}

function resolveHorizontalStretchTarget({ rooms, edge, groupStartIndex, groupEndIndex, clientX }: {
  rooms: readonly { left: number; right: number; roomIndex: number }[]
  edge: 'left' | 'right'
  groupStartIndex: number
  groupEndIndex: number
  clientX: number
}) {
  if (!rooms.length) return { startIndex: groupStartIndex, endIndex: groupEndIndex }
  const isRtl = rooms.length > 1 ? rooms[1].left < rooms[0].left : isRtlLayout()
  const physicalRooms = isRtl ? [...rooms].reverse() : rooms
  const startPos = physicalRooms.findIndex((r) => r.roomIndex === groupStartIndex)
  const endPos = physicalRooms.findIndex((r) => r.roomIndex === groupEndIndex)
  if (startPos < 0 || endPos < 0) return { startIndex: groupStartIndex, endIndex: groupEndIndex }
  const minPos = Math.min(startPos, endPos)
  const maxPos = Math.max(startPos, endPos)

  if (edge === 'right') {
    let targetEndPos = minPos
    for (let pos = minPos + 1; pos < physicalRooms.length; pos++) {
      const r = physicalRooms[pos]
      const width = Math.max(1, r.right - r.left)
      const threshold = pos > maxPos ? r.left + Math.min(24, width * 0.25) : (r.left + r.right) / 2
      if (clientX >= threshold) targetEndPos = pos
    }
    const a = physicalRooms[minPos].roomIndex
    const b = physicalRooms[targetEndPos].roomIndex
    return { startIndex: Math.min(a, b), endIndex: Math.max(a, b) }
  }

  let targetStartPos = maxPos
  for (let pos = maxPos - 1; pos >= 0; pos--) {
    const r = physicalRooms[pos]
    const width = Math.max(1, r.right - r.left)
    const threshold = pos < minPos ? r.right - Math.min(24, width * 0.25) : (r.left + r.right) / 2
    if (clientX <= threshold) targetStartPos = pos
  }
  const a = physicalRooms[targetStartPos].roomIndex
  const b = physicalRooms[maxPos].roomIndex
  return { startIndex: Math.min(a, b), endIndex: Math.max(a, b) }
}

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
  [key: string]: string | number | boolean | Record<string, string> | Speaker[] | Room | Moment | { name: string | Record<string, string>; color?: string } | undefined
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
  isMainStep?: boolean
  iso?: string
  label?: string
  classes?: { datebreak: boolean; gap: boolean; expandable: boolean; 'main-step': boolean; 'short-step': boolean; 'tiny-step': boolean }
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
  isUnassigning?: boolean
}>()

const emit = defineEmits([
  'startDragging',
  'editSession',
  'deleteSession',
  'assignMembers',
  'unscheduleSession',
  'createSession',
  'rescheduleSession',
  'stretchBreakRooms',
  'resizeBreakDuration',
  'actionError',
  'changeDay'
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

interface DraggedBreakGroupState {
  sessions: SessionDatum[]
  rooms: Room[]
  idsSet: Set<string>
  grabOffset: number
  spanCount: number
}

interface StretchState {
  pointerId: number
  edge: 'left' | 'right' | 'bottom'
  group: EditorBreakGroup<SessionDatum, Room>
  startClientY: number
  startScrollTop: number
  endAnchorY: number
  endAnchorSliceName: string | null
  cardMargin: number
  pointerClientX: number | null
  targetStartIndex: number
  targetEndIndex: number
  targetEnd: Moment
  legal: boolean
}

interface PendingKeyboardStretchFocus {
  edge: 'left' | 'right'
  targetRoomIds: Set<string>
  startMs: number
  endMs: number
  titleKey: string
  createdAt: number
}

const dragGroup = ref<DraggedBreakGroupState | null>(null)
const stretchPreview = ref<{ session: SessionDatum; start: Moment; end: Moment; legal: boolean; isDuration: boolean } | null>(null)
let stretchState: StretchState | null = null
let pendingKeyboardStretchFocus: PendingKeyboardStretchFocus | null = null

const draggedGroupIds = computed<Set<string>>(() => dragGroup.value?.idsSet ?? new Set())
const previewSession = computed<SessionDatum | null>(() => stretchPreview.value?.session ?? props.draggedSession)
const previewStartTime = computed<Moment | null>(() => stretchPreview.value?.start ?? hoverSlice.value?.time ?? null)
const previewEndTime = computed<Moment | null>(() => stretchPreview.value?.end ?? null)

watch(() => props.draggedSession, (val) => {
  if (!val) {
    dragGroup.value = null
  }
})

watch(() => props.draggedSession, (val) => {
  if (!val) {
    hoverSlice.value = null
    cachedGrid = null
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

const resolveDragTargets = (hoverRoomIndex: number) => {
  const group = dragGroup.value
  if (!group) {
    const room = visibleRooms.value[hoverRoomIndex]
    return {
      targetRooms: room ? [room] : [],
      startIndex: hoverRoomIndex,
      endIndex: hoverRoomIndex,
      validContiguous: hoverRoomIndex >= 0 && !!room,
    }
  }
  return resolveDraggedBreakTargets({
    visibleRooms: visibleRooms.value,
    fullRooms: props.rooms,
    hoverRoomIndex,
    grabOffset: group.grabOffset,
    spanCount: group.spanCount,
  })
}

const hoverSliceLegal = computed(() => {
  if (!hoverSlice.value || !hoverSlice.value.room || !props.draggedSession) return false
  const targets = resolveDragTargets(hoverSlice.value.roomIndex)
  if (!targets.validContiguous) return false
  if (props.allowOverlap) return true
  const start = hoverSlice.value.time.valueOf()
  const end = start + props.draggedSession.duration * 60_000
  const excludeIds = dragGroup.value?.idsSet ?? new Set([String(props.draggedSession.id)])
  return !hasRoomOverlap({
    targetRooms: targets.targetRooms,
    startMs: start,
    endMs: end,
    excludeIds,
    sessionsByRoom: sessionsByRoom.value,
  })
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

const isMainStepDate = (slice: Timeslice, step: number): boolean => {
  if (slice.datebreak) return true
  const minuteOfDay = slice.date.hours() * 60 + slice.date.minutes()
  return minuteOfDay % step === 0
}

const densityScale = computed(() => {
  if (props.density === 'compact') return 0.65
  if (props.density === 'comfortable') return 1.4
  return 1
})

const rowHeightPx = computed(() => {
  const step = timeStepMinutes()
  return Math.round(60 * (step / 30) * densityScale.value)
})

const visibleTimeslices = computed<Timeslice[]>(() => {
  const minimumSliceMins = timeStepMinutes()
  const baseHeight = rowHeightPx.value
  const rawSlices = timeslices.value
  const finerStep = Math.min(5, minimumSliceMins)
  const sliceNamesSet = new Set(rawSlices.map((s) => s.name))

  const sliceMeta = rawSlices.map((slice, index) => {
    const nextSlice = rawSlices[index + 1]
    const sliceMinutes = nextSlice ? Math.max(0, nextSlice.date.diff(slice.date, 'minutes')) : minimumSliceMins
    return {
      isMainStep: isMainStepDate(slice, minimumSliceMins),
      rowHeight: computeSliceRowHeight({
        stepMinutes: minimumSliceMins,
        sliceMinutes,
        baseRowHeightPx: baseHeight,
        isDatebreak: !!slice.datebreak,
      }),
    }
  })

  return rawSlices.map((slice, index) => {
    const { isMainStep, rowHeight } = sliceMeta[index]
    const nextSlice = rawSlices[index + 1]

    let nextMainIdx = -1
    if (isMainStep) {
      for (let j = index + 1; j < rawSlices.length; j++) {
        if (sliceMeta[j].isMainStep || rawSlices[j].isExpanded) {
          nextMainIdx = j
          break
        }
      }
    }
    const nextMainSlice = nextMainIdx > -1 ? rawSlices[nextMainIdx] : null

    let spanHeight = rowHeight
    if (isMainStep && nextMainIdx > index + 1) {
      spanHeight = 0
      for (let j = index; j < nextMainIdx; j++) {
        spanHeight += sliceMeta[j].rowHeight
      }
    }

    let expandable = false
    if (isMainStep && nextSlice) {
      const gapMins = nextSlice.date.diff(slice.date, 'minutes')
      if (gapMins > minimumSliceMins) {
        expandable = true
      } else if (!slice.datebreak) {
        const blockEnd = nextMainSlice && nextMainSlice.date.isSame(slice.date, 'day')
          ? nextMainSlice.date
          : slice.date.clone().add(minimumSliceMins, 'minutes')
        if (blockEnd.diff(slice.date, 'minutes') > finerStep) {
          const probe = slice.date.clone().add(finerStep, 'minutes')
          while (probe.isBefore(blockEnd)) {
            if (!sliceNamesSet.has(getSliceName(probe))) {
              expandable = true
              break
            }
            probe.add(finerStep, 'minutes')
          }
        }
      }
    }

    return {
      ...slice,
      isMainStep,
      iso: slice.date.format(),
      label: slice.datebreak ? slice.date.format('ddd[\n]DD. MMM') : slice.date.format('LT'),
      classes: {
        datebreak: !!slice.datebreak,
        gap: !!slice.gap,
        expandable,
        'main-step': isMainStep,
        'short-step': isMainStep && !slice.datebreak && spanHeight < 32,
        'tiny-step': isMainStep && !slice.datebreak && spanHeight <= 18,
      },
      style: isMainStep
        ? {
            'grid-column': '1',
            'grid-row': nextMainSlice ? `${slice.name} / ${nextMainSlice.name}` : slice.name,
          }
        : {
            'grid-column': '1',
            'grid-row': slice.name,
          },
      separatorStyle: { 'grid-area': `${slice.name} / 1 / auto / -1` },
    }
  })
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

const gridStyle = computed(() => {
  const scale = densityScale.value
  const height = rowHeightPx.value
  let rows = `[header] ${Math.round(52 * scale)}px `
  const step = timeStepMinutes()
  rows += timeslices.value.map((slice, index) => {
    const next = timeslices.value[index + 1]
    const minutes = next ? next.date.diff(slice.date, 'minutes') : step
    const minHeight = computeSliceRowHeight({
      stepMinutes: step,
      sliceMinutes: minutes,
      baseRowHeightPx: height,
      isDatebreak: !!slice.datebreak,
    })
    return `[${slice.name}] minmax(${minHeight}px, auto)`
  }).join(' ')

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

const conflictIndicatorStyles = computed<Record<string, string>[]>(() => {
  const styles: Record<string, string>[] = []
  const addRoomConflicts = (
    targetRooms: Room[],
    start: Moment,
    end: Moment,
    excludeIds: Set<string>,
    validContiguous: boolean
  ) => {
    if (!targetRooms.length) return
    const row = gridRowSpan(start, end)
    if (!validContiguous) {
      const startIdx = visibleRooms.value.indexOf(targetRooms[0])
      const endIdx = visibleRooms.value.indexOf(targetRooms[targetRooms.length - 1])
      if (startIdx > -1 && endIdx >= startIdx) {
        styles.push({ 'grid-row': row, 'grid-column': `${startIdx + 2} / ${endIdx + 3}` })
      }
      return
    }
    const startMs = start.valueOf()
    const endMs = end.valueOf()
    for (const room of targetRooms) {
      if (hasRoomOverlap({ targetRooms: [room], startMs, endMs, excludeIds, sessionsByRoom: sessionsByRoom.value })) {
        const idx = visibleRooms.value.indexOf(room)
        if (idx > -1) {
          styles.push({ 'grid-row': row, 'grid-column': `${idx + 2} / ${idx + 3}` })
        }
      }
    }
  }

  if (stretchPreview.value && !stretchPreview.value.legal && stretchState) {
    const targetRooms = visibleRooms.value.slice(stretchState.targetStartIndex, stretchState.targetEndIndex + 1)
    const excludeIds = new Set(stretchState.group.sessions.map((s) => String(s.id)))
    addRoomConflicts(
      targetRooms,
      stretchPreview.value.start,
      stretchPreview.value.end,
      excludeIds,
      areRoomsContiguous(targetRooms, props.rooms)
    )
    return styles
  }

  if (props.draggedSession && hoverSlice.value && !hoverSliceLegal.value && !props.allowOverlap) {
    const targets = resolveDragTargets(hoverSlice.value.roomIndex)
    const start = hoverSlice.value.time
    const end = start.clone().add(props.draggedSession.duration, 'minutes')
    const excludeIds = dragGroup.value?.idsSet ?? new Set([String(props.draggedSession.id)])
    if (!targets.targetRooms.length && hoverSlice.value.roomIndex > -1) {
      styles.push({
        'grid-row': gridRowSpan(start, end),
        'grid-column': `${hoverSlice.value.roomIndex + 2} / ${hoverSlice.value.roomIndex + 3}`,
      })
    } else {
      addRoomConflicts(targets.targetRooms, start, end, excludeIds, targets.validContiguous)
    }
  }

  return styles
})

const gridClasses = computed(() => {
  const result: string[] = []
  if (props.draggedSession || stretchPreview.value) result.push('is-dragging')
  if ((hoverSlice.value && props.draggedSession && !hoverSliceLegal.value) || (stretchPreview.value && !stretchPreview.value.legal)) {
    result.push('illegal-hover')
  }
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

const visibleRooms = computed(() => {
  return props.rooms.filter(room => !hiddenRooms.value.includes(room))
})

watch([visibleRooms, visibleTimeslices, gridStyle], () => {
  cachedGrid = null
})

const visibleSessions = computed(() => {
  return props.sessions.filter(session => !hiddenRooms.value.includes(session.room))
})

const groupedBreaks = computed(() =>
  groupEditorBreaks({
    sessions: visibleSessions.value,
    visibleRooms: visibleRooms.value,
    fullRooms: props.rooms,
    allowOverlap: !!props.allowOverlap,
  })
)

const displayedSessions = computed(() => groupedBreaks.value.visibleSessions)
const breakGroupsByHeadId = computed(() => groupedBreaks.value.breakGroupsByHeadId)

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

const sessionWithGroupPayload = (session: SessionDatum) => {
  const group = breakGroupsByHeadId.value.get(String(session.id))
  if (!group || group.sessions.length <= 1) return session
  return {
    ...session,
    groupIds: group.sessions.map((item) => item.id),
    groupRooms: group.rooms,
  }
}

const onEditSession = (session: SessionDatum) => {
  emit('editSession', sessionWithGroupPayload(session))
}

const startDragging = ({ session, event }: DragEventPayload) => {
  refreshGridOffset()
  dragPointerY = event.clientY
  const group = breakGroupsByHeadId.value.get(String(session.id))
  if (group && group.sessions.length > 1) {
    ensureCachedGrid()
    let grabRoomIndex = group.startIndex
    if (cachedGrid) {
      const hoveredRoom = cachedGrid.rooms.find((r) => event.clientX >= r.left && event.clientX < r.right)
      if (hoveredRoom) {
        grabRoomIndex = Math.max(group.startIndex, Math.min(group.endIndex, hoveredRoom.roomIndex))
      }
    }
    dragGroup.value = {
      sessions: group.sessions,
      rooms: group.rooms,
      idsSet: new Set(group.sessions.map((item) => String(item.id))),
      grabOffset: grabRoomIndex - group.startIndex,
      spanCount: group.rooms.length,
    }
  } else {
    dragGroup.value = null
  }
  dragStart.value = {
    x: event.clientX,
    y: event.clientY,
    session,
    now: moment(),
  }
  emit('startDragging', { event, session: sessionWithGroupPayload(session) })
}

const emitMoveForDrag = (slot: { time: Moment; room: Room; roomIndex: number }): boolean => {
  if (!props.draggedSession || !hoverSliceLegal.value) return false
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
          name: slot.room.name,
        },
      },
    })
    return true
  }

  const group = dragGroup.value
  if (group && group.sessions.length > 1) {
    const targets = resolveDragTargets(slot.roomIndex)
    if (!targets.validContiguous) return false
    emit('rescheduleSession', {
      session: props.draggedSession,
      groupSessions: group.sessions,
      targetRooms: targets.targetRooms,
      start: start.format(),
      end: end.format(),
      room: targets.targetRooms[0],
    })
  } else {
    emit('rescheduleSession', {
      session: props.draggedSession,
      start: start.format(),
      end: end.format(),
      room: slot.room,
    })
  }
  return true
}

const stopDragging = (event: PointerEvent) => {
  if (dragStart.value && props.draggedSession) {
    const distance = Math.abs(dragStart.value.x - event.clientX) + Math.abs(dragStart.value.y - event.clientY)
    const timeDiff = moment().diff(dragStart.value.now, 'ms')
    const session = dragStart.value.session
    dragStart.value = null

    if (distance < 6 && timeDiff < 300) {
      emit('editSession', sessionWithGroupPayload(session))
      return
    }
  }

  if (!props.draggedSession) return
  if (pointerRaf !== null) {
    cancelAnimationFrame(pointerRaf)
    pointerRaf = null
  }
  updateHoverSlice(event)
  if (!hoverSlice.value) return
  if (!hoverSliceLegal.value) {
    if (!props.draggedSession.code && !props.allowOverlap) {
      const targets = resolveDragTargets(hoverSlice.value.roomIndex)
      emit(
        'actionError',
        targets.validContiguous
          ? $t('Cannot place break: conflicting session exists in target room.')
          : $t('Cannot place break across non-adjacent or hidden rooms.')
      )
    }
    cachedGrid = null
    hoverSlice.value = null
    return
  }
  emitMoveForDrag(hoverSlice.value)
  cachedGrid = null
  hoverSlice.value = null
}

const expandTimeslice = (slice: Timeslice) => {
  cachedGrid = null
  const slices = visibleTimeslices.value
  const index = slices.indexOf(slice)
  const minimumSliceMins = timeStepMinutes()
  if (index < 0 || index + 1 >= slices.length) {
    expandedTimes.value.push(slice.date.clone().add(Math.min(5, minimumSliceMins), 'm'))
  } else {
    const nextSlice = slices[index + 1]
    const gapMins = nextSlice.date.diff(slice.date, 'minutes')
    let end = nextSlice.date.clone()
    let interval = minimumSliceMins
    if (gapMins <= minimumSliceMins) {
      interval = Math.min(5, minimumSliceMins)
      const nextMain = slices.slice(index + 1).find((candidate) => candidate.isMainStep)
      end = nextMain && nextMain.date.isSame(slice.date, 'day')
        ? nextMain.date.clone()
        : slice.date.clone().add(minimumSliceMins, 'minutes')
    }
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

const ensureCachedGrid = () => {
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
  return cachedGrid
}

const getTimeAndRoomFromPoint = (clientX: number, clientY: number) => {
  const gridRects = ensureCachedGrid()
  if (!gridRects) return null

  const room = gridRects.rooms.find((r) => clientX >= r.left && clientX < r.right)
  if (!room) return null

  const slice = gridRects.slices.find((s) => clientY >= s.top && clientY < s.bottom)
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

  hoverSlice.value = {
    time: slot.time,
    name: slot.name,
    roomIndex: slot.roomIndex,
    room: slot.room,
    duration: props.draggedSession.duration,
  }
  const placed = emitMoveForDrag(slot)
  hoverSlice.value = null
  return placed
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
  if (dragGroup.value && dragGroup.value.spanCount > 1 && visibleRooms.value.length) {
    const startColIdx = Math.max(0, Math.min(visibleRooms.value.length - 1, slot.roomIndex - dragGroup.value.grabOffset))
    const endColIdx = Math.min(visibleRooms.value.length - 1, startColIdx + dragGroup.value.spanCount - 1)
    previewStyle.value = {
      'grid-row': gridRowSpan(slot.time, end),
      'grid-column': `${startColIdx + 2} / ${endColIdx + 3}`,
    }
    return
  }
  let col = slot.roomIndex + 2
  if (props.allowOverlap) {
    const layout = shiftColumnLayout.value.get(slot.room.id)
    if (layout) col = layout.colStart
  }
  previewStyle.value = {
    'grid-row': gridRowSpan(slot.time, end),
    'grid-column': `${col} / ${col + 1}`,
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

const resolveGroupForSession = (session: SessionDatum): EditorBreakGroup<SessionDatum, Room> | null => {
  const existing = breakGroupsByHeadId.value.get(String(session.id))
  if (existing) return existing
  const roomIndex = findRoomIndex(session.room, visibleRooms.value)
  if (roomIndex < 0) return null
  return {
    head: session,
    sessions: [session],
    rooms: [session.room],
    startIndex: roomIndex,
    endIndex: roomIndex,
  }
}

const isStretchValid = (group: EditorBreakGroup<SessionDatum, Room>, targetRooms: Room[], start: Moment, end: Moment): boolean => {
  if (!targetRooms.length || !areRoomsContiguous(targetRooms, props.rooms)) return false
  if (props.allowOverlap) return true
  const excludeIds = new Set(group.sessions.map((item) => String(item.id)))
  return !hasRoomOverlap({
    targetRooms,
    startMs: start.valueOf(),
    endMs: end.valueOf(),
    excludeIds,
    sessionsByRoom: sessionsByRoom.value,
  })
}

const clientYToDurationEnd = (clientY: number, state: StretchState): Moment => {
  const gridRects = ensureCachedGrid()
  const dayStart = state.group.head.start.clone().startOf('day')
  const dayEnd = dayStart.clone().add(1, 'day')
  const dayEndMinutes = Math.max(1, dayEnd.diff(dayStart, 'minutes'))
  const step = timeStepMinutes()
  const snapStep = Math.min(5, step)
  const startMinutes = state.group.head.start.diff(dayStart, 'minutes')

  let endLineY = state.endAnchorY - ((scrollParent.value?.scrollTop ?? 0) - state.startScrollTop)
  if (state.endAnchorSliceName && gridRects) {
    const endSlice = gridRects.slices.find((s) => s.name === state.endAnchorSliceName)
    if (endSlice) endLineY = endSlice.top
  }
  const scrollDelta = (scrollParent.value?.scrollTop ?? 0) - state.startScrollTop
  const targetY = endLineY + (clientY - state.startClientY) + scrollDelta

  let rawMinutes = state.group.head.end.diff(dayStart, 'minutes')
  const daySlices = (gridRects?.slices ?? []).filter((s) => s.time.isSame(dayStart, 'day'))
  if (daySlices.length) {
    const lastDaySlice = daySlices[daySlices.length - 1]
    const lastSliceNext = gridRects!.slices[gridRects!.slices.indexOf(lastDaySlice) + 1]
    if (targetY <= daySlices[0].top) {
      const pxPerMin = rowHeightPx.value / step
      rawMinutes = daySlices[0].time.diff(dayStart, 'minutes') - (daySlices[0].top - targetY) / pxPerMin
    } else if (targetY >= lastDaySlice.bottom) {
      const endRefTime = lastSliceNext ? lastSliceNext.time : dayEnd
      const endRefMin = endRefTime.isSame(dayStart, 'day') ? endRefTime.diff(dayStart, 'minutes') : dayEndMinutes
      const pxPerMin = rowHeightPx.value / step
      rawMinutes = endRefMin + (targetY - lastDaySlice.bottom) / pxPerMin
    } else {
      for (let i = 0; i < daySlices.length; i++) {
        const cur = daySlices[i]
        const nextTime = daySlices[i + 1]?.time ?? (lastSliceNext ? lastSliceNext.time : dayEnd)
        const curStartMin = cur.time.diff(dayStart, 'minutes')
        const curEndMin = nextTime.isSame(dayStart, 'day') ? nextTime.diff(dayStart, 'minutes') : dayEndMinutes
        if (targetY >= cur.top && targetY <= cur.bottom) {
          const spanPx = Math.max(1, cur.bottom - cur.top)
          const ratio = Math.max(0, Math.min(1, (targetY - cur.top) / spanPx))
          rawMinutes = curStartMin + ratio * (curEndMin - curStartMin)
          break
        }
      }
    }
  }

  const snapped = Math.round(rawMinutes / snapStep) * snapStep
  const minMinutes = Math.min(dayEndMinutes, startMinutes + snapStep)
  const clamped = Math.max(minMinutes, Math.min(dayEndMinutes, snapped))
  return dayStart.clone().add(clamped, 'minutes')
}

const durationPreviewHeightPx = (state: StretchState, targetEnd: Moment): number | null => {
  const gridRects = ensureCachedGrid()
  if (!gridRects?.slices.length) return null
  const dayStart = state.group.head.start.clone().startOf('day')
  const dayEnd = dayStart.clone().add(1, 'day')
  const dayEndMinutes = Math.max(1, dayEnd.diff(dayStart, 'minutes'))
  const daySlices = gridRects.slices.filter((s) => s.time.isSame(dayStart, 'day'))
  if (!daySlices.length) return null

  const startName = getSliceName(state.group.head.start)
  const startSlice = daySlices.find((s) => s.name === startName)
    ?? daySlices.find((s) => s.name === getSliceName(floorToStep(state.group.head.start)))
  if (!startSlice) return null

  const step = timeStepMinutes()
  const pxPerMin = rowHeightPx.value / step
  const endMinutes = targetEnd.isSame(dayStart, 'day')
    ? targetEnd.diff(dayStart, 'minutes')
    : dayEndMinutes

  const lastDaySlice = daySlices[daySlices.length - 1]
  const lastSliceNext = gridRects.slices[gridRects.slices.indexOf(lastDaySlice) + 1]
  const lastEndRef = lastSliceNext ? lastSliceNext.time : dayEnd
  const lastEndMin = lastEndRef.isSame(dayStart, 'day') ? lastEndRef.diff(dayStart, 'minutes') : dayEndMinutes

  let endLineY = lastDaySlice.bottom + (endMinutes - lastEndMin) * pxPerMin
  for (let i = 0; i < daySlices.length; i++) {
    const cur = daySlices[i]
    const nextTime = daySlices[i + 1]?.time ?? lastEndRef
    const curStartMin = cur.time.diff(dayStart, 'minutes')
    const curEndMin = nextTime.isSame(dayStart, 'day') ? nextTime.diff(dayStart, 'minutes') : dayEndMinutes
    if (endMinutes <= curEndMin) {
      const spanMin = Math.max(1, curEndMin - curStartMin)
      const ratio = Math.max(0, Math.min(1, (endMinutes - curStartMin) / spanMin))
      endLineY = cur.top + ratio * (cur.bottom - cur.top)
      break
    }
  }

  return Math.max(1, Math.round(endLineY - startSlice.top - state.cardMargin * 2))
}

const horizontalPreviewStyle = (state: StretchState): Record<string, string> | null => {
  if (state.pointerClientX == null || !grid.value) return null
  const gridRects = ensureCachedGrid()
  if (!gridRects?.rooms.length) return null
  const rooms = gridRects.rooms
  const isRtl = rooms.length > 1 ? rooms[1].left < rooms[0].left : isRtlLayout()
  const anchorStart = rooms[state.group.startIndex]
  const anchorEnd = rooms[state.group.endIndex]
  if (!anchorStart || !anchorEnd) return null
  const gridLeft = grid.value.getBoundingClientRect().left
  const margin = state.cardMargin
  const leftmostGroupRoom = isRtl ? anchorEnd : anchorStart
  const rightmostGroupRoom = isRtl ? anchorStart : anchorEnd
  const gridMinLeft = Math.min(...rooms.map((r) => r.left))
  const gridMaxRight = Math.max(...rooms.map((r) => r.right))

  if (state.edge === 'right') {
    const leftPx = (leftmostGroupRoom.left - gridLeft) + margin
    const minRightPx = (leftmostGroupRoom.right - gridLeft) - margin
    const maxRightPx = (gridMaxRight - gridLeft) - margin
    const liveRightPx = Math.max(minRightPx, Math.min(maxRightPx, state.pointerClientX - gridLeft))
    return {
      'grid-row': gridRowSpan(state.group.head.start, state.targetEnd),
      'grid-column': '1 / -1',
      left: `${Math.round(leftPx)}px`,
      right: 'auto',
      width: `${Math.max(1, Math.round(liveRightPx - leftPx))}px`,
    }
  }

  const rightPx = (rightmostGroupRoom.right - gridLeft) - margin
  const minLeftPx = (gridMinLeft - gridLeft) + margin
  const maxLeftPx = (rightmostGroupRoom.left - gridLeft) + margin
  const liveLeftPx = Math.min(maxLeftPx, Math.max(minLeftPx, state.pointerClientX - gridLeft))
  return {
    'grid-row': gridRowSpan(state.group.head.start, state.targetEnd),
    'grid-column': '1 / -1',
    left: `${Math.round(liveLeftPx)}px`,
    right: 'auto',
    width: `${Math.max(1, Math.round(rightPx - liveLeftPx))}px`,
  }
}

const updateStretchPreview = () => {
  if (!stretchState) {
    stretchPreview.value = null
    return
  }
  const { edge, group, targetStartIndex, targetEndIndex, targetEnd, legal } = stretchState
  if (edge === 'bottom') {
    const heightPx = durationPreviewHeightPx(stretchState, targetEnd)
    previewStyle.value = heightPx != null
      ? {
          'grid-row': `${getSliceName(group.head.start)} / auto`,
          'grid-column': `${targetStartIndex + 2} / ${targetEndIndex + 3}`,
          height: `${heightPx}px`,
        }
      : {
          'grid-row': gridRowSpan(group.head.start, targetEnd),
          'grid-column': `${targetStartIndex + 2} / ${targetEndIndex + 3}`,
        }
  } else {
    previewStyle.value = horizontalPreviewStyle(stretchState) ?? {
      'grid-row': gridRowSpan(group.head.start, targetEnd),
      'grid-column': `${targetStartIndex + 2} / ${targetEndIndex + 3}`,
    }
  }
  stretchPreview.value = {
    session: group.head,
    start: group.head.start,
    end: targetEnd,
    legal,
    isDuration: edge === 'bottom',
  }
}

const onStretchPointerMove = (e: PointerEvent) => {
  if (!stretchState || e.pointerId !== stretchState.pointerId) return
  const gridRects = ensureCachedGrid()
  if (!gridRects) return
  const { group, edge } = stretchState

  if (edge === 'bottom') {
    const targetEnd = clientYToDurationEnd(e.clientY, stretchState)
    stretchState.targetEnd = targetEnd
    stretchState.legal = isStretchValid(group, group.rooms, group.head.start, targetEnd)
  } else {
    stretchState.pointerClientX = e.clientX
    const { startIndex, endIndex } = resolveHorizontalStretchTarget({
      rooms: gridRects.rooms,
      edge,
      groupStartIndex: group.startIndex,
      groupEndIndex: group.endIndex,
      clientX: e.clientX,
    })
    stretchState.targetStartIndex = startIndex
    stretchState.targetEndIndex = endIndex
    const targetRooms = visibleRooms.value.slice(startIndex, endIndex + 1)
    stretchState.legal = isStretchValid(group, targetRooms, group.head.start, group.head.end)
  }
  updateStretchPreview()
}

const cleanupStretch = () => {
  window.removeEventListener('pointermove', onStretchPointerMove)
  window.removeEventListener('pointerup', onStretchPointerUp)
  window.removeEventListener('pointercancel', onStretchPointerCancel)
  stretchState = null
  stretchPreview.value = null
  previewStyle.value = {}
}

const onStretchPointerCancel = (e: PointerEvent) => {
  if (!stretchState || e.pointerId !== stretchState.pointerId) return
  cleanupStretch()
}

const onStretchPointerUp = (e: PointerEvent) => {
  if (!stretchState || e.pointerId !== stretchState.pointerId) return
  const finalState = stretchState
  cleanupStretch()
  if (!finalState) return
  const { edge, group, targetStartIndex, targetEndIndex, targetEnd } = finalState
  const targetRooms = visibleRooms.value.slice(targetStartIndex, targetEndIndex + 1)
  const legalNow = edge === 'bottom'
    ? isStretchValid(group, group.rooms, group.head.start, targetEnd)
    : isStretchValid(group, targetRooms, group.head.start, group.head.end)
  if (!legalNow) {
    emit(
      'actionError',
      areRoomsContiguous(targetRooms, props.rooms)
        ? $t('Cannot stretch break: conflicting session exists in target room.')
        : $t('Cannot stretch break across hidden rooms.')
    )
    return
  }

  if (edge === 'bottom') {
    if (targetEnd.isSame(group.head.end)) return
    emit('resizeBreakDuration', {
      groupSessions: group.sessions,
      start: group.head.start.format(),
      end: targetEnd.format(),
    })
    return
  }

  if (targetStartIndex === group.startIndex && targetEndIndex === group.endIndex) return
  emit('stretchBreakRooms', {
    groupSessions: group.sessions,
    currentRooms: group.rooms,
    targetRooms,
    start: group.head.start.format(),
    end: group.head.end.format(),
    title: group.head.title,
    description: group.head.abstract,
  })
}

const startStretch = ({ session, edge, event }: { session: SessionDatum; edge: 'left' | 'right' | 'bottom'; event: PointerEvent }) => {
  if (props.draggedSession || stretchState) return
  const group = resolveGroupForSession(session)
  if (!group) return
  const gridRects = ensureCachedGrid()
  const cardEl = (event.target as HTMLElement)?.closest('.c-linear-schedule-session') as HTMLElement | null
  const cardMargin = props.density === 'compact' ? 4 : props.density === 'comfortable' ? 12 : 8
  const endSliceName = getSliceName(group.head.end)
  const matchingEndSlice = gridRects?.slices.find((s) => s.name === endSliceName)
  const endAnchorY = matchingEndSlice
    ? matchingEndSlice.top
    : ((cardEl?.getBoundingClientRect().bottom ?? event.clientY) + cardMargin)

  stretchState = {
    pointerId: event.pointerId,
    edge,
    group,
    startClientY: event.clientY,
    startScrollTop: scrollParent.value?.scrollTop ?? 0,
    endAnchorY,
    endAnchorSliceName: matchingEndSlice ? endSliceName : null,
    cardMargin,
    pointerClientX: null,
    targetStartIndex: group.startIndex,
    targetEndIndex: group.endIndex,
    targetEnd: group.head.end.clone(),
    legal: true,
  }
  updateStretchPreview()
  window.addEventListener('pointermove', onStretchPointerMove)
  window.addEventListener('pointerup', onStretchPointerUp)
  window.addEventListener('pointercancel', onStretchPointerCancel)
}

const stepStretch = ({ session, edge, delta }: { session: SessionDatum; edge: 'left' | 'right' | 'bottom'; delta: -1 | 1 }) => {
  const group = resolveGroupForSession(session)
  if (!group) return
  if (edge === 'bottom') {
    const snapStep = Math.min(5, timeStepMinutes())
    const dayStart = group.head.start.clone().startOf('day')
    const maxEnd = dayStart.clone().add(1, 'day')
    const nextEnd = group.head.end.clone().add(delta * snapStep, 'minutes')
    if (delta < 0) {
      const minEnd = group.head.start.clone().add(snapStep, 'minutes')
      if (group.head.end.isSameOrBefore(minEnd)) return
      const clampedEnd = nextEnd.isBefore(minEnd) ? minEnd : nextEnd
      if (clampedEnd.isSameOrAfter(group.head.end)) return
      emit('resizeBreakDuration', {
        groupSessions: group.sessions,
        start: group.head.start.format(),
        end: clampedEnd.format(),
      })
      return
    }
    const minEnd = moment.min(maxEnd, group.head.start.clone().add(snapStep, 'minutes'))
    const clampedEnd = nextEnd.isBefore(minEnd) ? minEnd : (nextEnd.isAfter(maxEnd) ? maxEnd : nextEnd)
    if (clampedEnd.isSame(group.head.end)) return
    if (!isStretchValid(group, group.rooms, group.head.start, clampedEnd)) {
      emit('actionError', $t('Cannot stretch break: conflicting session exists in target room.'))
      return
    }
    emit('resizeBreakDuration', {
      groupSessions: group.sessions,
      start: group.head.start.format(),
      end: clampedEnd.format(),
    })
    return
  }

  const gridRects = ensureCachedGrid()
  const rooms = gridRects?.rooms ?? []
  const isRtl = rooms.length > 1 ? rooms[1].left < rooms[0].left : isRtlLayout()
  let nextStart = group.startIndex
  let nextEnd = group.endIndex
  if (!isRtl) {
    if (edge === 'left') nextStart = Math.max(0, Math.min(group.endIndex, group.startIndex + delta))
    else nextEnd = Math.min(visibleRooms.value.length - 1, Math.max(group.startIndex, group.endIndex + delta))
  } else {
    if (edge === 'left') nextEnd = Math.min(visibleRooms.value.length - 1, Math.max(group.startIndex, group.endIndex - delta))
    else nextStart = Math.max(0, Math.min(group.endIndex, group.startIndex - delta))
  }
  if (nextStart === group.startIndex && nextEnd === group.endIndex) return
  const targetRooms = visibleRooms.value.slice(nextStart, nextEnd + 1)
  if (!isStretchValid(group, targetRooms, group.head.start, group.head.end)) {
    emit(
      'actionError',
      areRoomsContiguous(targetRooms, props.rooms)
        ? $t('Cannot stretch break: conflicting session exists in target room.')
        : $t('Cannot stretch break across hidden rooms.')
    )
    return
  }
  pendingKeyboardStretchFocus = {
    edge,
    targetRoomIds: new Set(targetRooms.map((r) => String(r.id))),
    startMs: group.head.start.valueOf(),
    endMs: group.head.end.valueOf(),
    titleKey: canonicalTitleKey(group.head.title),
    createdAt: Date.now(),
  }
  emit('stretchBreakRooms', {
    groupSessions: group.sessions,
    currentRooms: group.rooms,
    targetRooms,
    start: group.head.start.format(),
    end: group.head.end.format(),
    title: group.head.title,
    description: group.head.abstract,
  })
}

watch(displayedSessions, () => {
  const pending = pendingKeyboardStretchFocus
  if (!pending || !rootEl.value) return
  if (Date.now() - pending.createdAt > 5000) {
    pendingKeyboardStretchFocus = null
    return
  }
  const active = document.activeElement
  if (active && active !== document.body && active.closest('.c-grid-schedule') === rootEl.value && active.classList.contains(`handle-${pending.edge}`)) {
    return
  }
  const match = displayedSessions.value.find((session) => {
    if (session.code || !session.room || !session.start || !session.end) return false
    if (session.start.valueOf() !== pending.startMs || session.end.valueOf() !== pending.endMs) return false
    if (canonicalTitleKey(session.title) !== pending.titleKey) return false
    return pending.targetRoomIds.has(String(session.room.id))
  })
  if (!match) return
  const handle = rootEl.value.querySelector<HTMLElement>(
    `[data-session-id="${String(match.id)}"] .handle-${pending.edge}`
  )
  if (handle) {
    handle.focus({ preventScroll: true })
    if (Number(match.id) > 0) {
      pendingKeyboardStretchFocus = null
    }
  }
}, { flush: 'post' })

const sessionStyles = computed(() => {
  const map = new Map<number | string, Record<string, string | number>>()
  for (const session of displayedSessions.value) {
    const style = getSessionStyle(session)
    const group = breakGroupsByHeadId.value.get(String(session.id))
    if (group && group.endIndex > group.startIndex) {
      style['grid-column'] = `${group.startIndex + 2} / ${group.endIndex + 3}`
    }
    map.set(session.id, style)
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
  cleanupStretch()
  timesliceRefs.value = []
  document.removeEventListener('pointermove', onDocPointerMove)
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
			&.is-duration-stretch
				bottom: auto
			&.is-stretch-preview .c-linear-schedule-session
				min-height: 96px
				height: 100%
		&.illegal-hover
			cursor: not-allowed
			.c-linear-schedule-session
				cursor: not-allowed
			> .placing-preview-slot .c-linear-schedule-session
				outline: 2px solid #b23e65
				opacity: 0.65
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

		.c-linear-schedule-session
			min-width: 0
			z-index: 10
			transition: padding 0.2s ease, font-size 0.2s ease
			&.short-session
				align-self: start
	&.fine-steps
		.timeslice
			padding: 4px 4px 0 4px
			font-size: 11px
			line-height: 1.15
	.timeslice
		color: $clr-secondary-text-light
		padding: 8px 10px 0 10px
		overflow: hidden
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
		contain: paint
		transition: padding 0.2s ease, font-size 0.2s ease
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
			line-height: 1.3
			padding: 4px
		&.expandable:hover
			background-color: $clr-grey-200
			cursor: pointer
			.expand
				display: block
				width: 20px
				margin: 4px auto
				path
					fill: $clr-grey-500

	// Density: compact
	&.density-compact
		.timeslice
			padding: 4px 6px 0 6px
			font-size: 12px
		.grid-viewport .grid
			.c-linear-schedule-session, .break
				margin: 4px 3px
				min-height: 48px
				font-size: 12px
		.grid > .placing-preview-slot.is-stretch-preview .c-linear-schedule-session
			min-height: 48px
		.c-linear-schedule-session
			min-height: 48px
			font-size: 12px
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
			padding: 12px 14px 0 14px
			font-size: 15px
		.grid-viewport .grid
			.c-linear-schedule-session, .break
				margin: 12px 9px
				min-height: 120px
				font-size: 15px
		.grid > .placing-preview-slot.is-stretch-preview .c-linear-schedule-session
			min-height: 120px
		.c-linear-schedule-session
			min-height: 120px
			font-size: 15px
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

	.grid > .timeslice:not(.main-step)
		padding: 0
		border-top: none
		background-color: transparent
		min-height: 0
		line-height: 0
		font-size: 0
		z-index: 24
		pointer-events: none
		&.expanded-substep
			display: flex
			align-items: center
			justify-content: center
			padding: 0 4px
			font-size: 10px
			line-height: 1
			color: $clr-secondary-text-light
			background-color: $clr-grey-50
			border-top: 1px dashed $clr-dividers-light
			z-index: 26
	.grid > .timeslice.main-step
		align-self: stretch
		&.short-step
			padding: 2px 4px 0 4px
			font-size: 11px
			line-height: 1.15
			display: flex
			align-items: center
			justify-content: center
			gap: 4px
			.expand
				width: 14px
				margin: 0
		&.tiny-step
			padding: 0 4px
			font-size: 9px
			line-height: 1
			.expand
				width: 10px
				height: 8px

	.grid > .timeseparator
		height: 1px
		background-color: $clr-dividers-light
		position: relative
		z-index: 0
		pointer-events: none
		align-self: start
		&.expanded-substep
			opacity: 0.55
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
	#hidden-rooms
		left: 16px
		right: auto
</style>
