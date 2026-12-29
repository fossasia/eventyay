/**
 * The caption lines on screen, built from VoxBento's caption messages.
 *
 * A sentence grows in a live line and is then replaced by its final text. Final sentences have a
 * `segment_id` and a rising `seq`. After a reconnect one can arrive again or late.
 */
export function createCaptionLines() {
	return { lines: [], nextId: 1, liveId: null }
}

export function applyCaption(state, message, maxLines) {
	const text = typeof message.text === 'string' ? message.text.trim() : ''
	const segmentId = message.segment_id || null
	const committed = segmentId && state.lines.find(line => line.segmentId === segmentId && line.id !== state.liveId)

	if (message.status === 'clear') {
		// VoxBento clears between sentences, so only what was not finished goes.
		return dropLiveLine(state)
	}
	if (!text) return state
	if (committed) {
		// A late partial of a finished sentence must not show it twice.
		return message.status === 'partial' ? state : withLines(state, state.lines.map(line => line === committed ? {...line, text} : line))
	}

	const isPartial = message.status === 'partial'
	const live = state.lines.find(line => line.id === state.liveId)
	// A late final of an earlier sentence leaves the one that is being said alone.
	const isLive = live && (isPartial || !segmentId || !live.segmentId || live.segmentId === segmentId)
	const line = { id: isLive ? live.id : state.nextId, text, segmentId, seq: message.seq ?? null }
	const others = isLive ? state.lines.filter(item => item !== live) : state.lines
	const next = {
		...state,
		nextId: isLive ? state.nextId : state.nextId + 1,
		liveId: isPartial ? line.id : isLive ? null : state.liveId
	}
	return withLines(next, insert(others, line, live), maxLines)
}

/** What was being said when the connection ended will not be finished. */
export function dropLiveLine(state) {
	if (state.liveId === null) return state
	return { ...state, liveId: null, lines: state.lines.filter(line => line.id !== state.liveId) }
}

/** Put a late sentence before the ones that were said after it, including the one being said. */
function insert(lines, line, live) {
	const later = line.seq === null ? -1 : lines.findIndex(item => item === live || (item.seq !== null && item.seq > line.seq))
	return later < 0 ? [...lines, line] : [...lines.slice(0, later), line, ...lines.slice(later)]
}

function withLines(state, lines, maxLines = Infinity) {
	const kept = lines.length > maxLines ? lines.slice(-maxLines) : lines
	const isLiveKept = kept.some(line => line.id === state.liveId)
	return { ...state, lines: kept, liveId: isLiveKept ? state.liveId : null }
}

const MAX_RECONNECT_DELAY_MS = 15000

/** Wait longer after each failure, with some chance so that a full room does not come back all at once. */
export function reconnectDelay(attempt, random = Math.random) {
	const base = Math.min(1000 * 2 ** attempt, MAX_RECONNECT_DELAY_MS)
	return Math.min(Math.round(base * (0.75 + random() * 0.5)), MAX_RECONNECT_DELAY_MS)
}
