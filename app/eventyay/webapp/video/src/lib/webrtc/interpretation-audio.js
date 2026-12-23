import { WhepClient } from './whep.js'

// An interpreter can go on air at any moment, so keep asking, but not every second for a whole talk.
const RETRY_DELAYS_MS = [2000, 3000, 5000, 8000]
// WebRTC often recovers from "disconnected" by itself.
const DISCONNECTED_GRACE_MS = 4000
// VoxBento streams silence while nobody is on air, and so does a muted microphone.
const LISTEN_INTERVAL_MS = 500
const MAX_SILENCE_MS = 10000
// The first statistics can take a moment; some browsers never report the sound energy.
const MAX_UNKNOWN_MS = 3000

/**
 * Plays an interpreter's WHEP stream and keeps trying while there is none.
 *
 * There is no stream, or only silence, before the interpreter goes on air, during a break or after a
 * network problem. `onPlaying` and `onWaiting` say which it is, so that the original sound can fill the gap.
 */
export class InterpretationAudio {
	constructor(url, audioElement, { onPlaying, onWaiting, createClient, timers } = {}) {
		this.url = url
		this.audioElement = audioElement
		this.onPlaying = onPlaying || (() => {})
		this.onWaiting = onWaiting || (() => {})
		this.createClient = createClient || ((...args) => new WhepClient(...args))
		this.timers = timers || {
			set: (callback, delay) => setTimeout(callback, delay),
			clear: (id) => clearTimeout(id)
		}
		this.client = null
		this.timer = null
		this.listenTimer = null
		this.energy = 0
		this.silentMs = 0
		this.unknownMs = 0
		this.failures = 0
		this.isPlaying = false
		this.isStopped = false
	}

	start() {
		this.onWaiting()
		return this.connect()
	}

	stop() {
		this.isStopped = true
		this.clearTimer()
		this.dropClient()
	}

	async connect() {
		this.clearTimer()
		const client = this.createClient(this.url, this.audioElement, {
			onStateChange: (state) => {
				if (client === this.client) this.onStateChange(state)
			}
		})
		this.client = client
		try {
			await client.connect()
		} catch {
			// Mostly a 404: nobody is on air yet. WhepClient has logged it.
			if (client === this.client) this.retry()
		}
	}

	onStateChange(state) {
		if (state === 'connected') {
			this.clearTimer()
			this.failures = 0
			if (this.listenTimer === null) this.listen(this.client)
		} else if (state === 'disconnected') {
			this.schedule(() => this.retry(), DISCONNECTED_GRACE_MS)
		} else if (state === 'failed' || state === 'closed') {
			this.retry()
		}
	}

	async listen(client) {
		let energy = null
		try {
			energy = await client.soundEnergy()
		} catch {
			// getStats() rejects when the connection closes mid-poll. Treat it as no reading and keep listening.
		}
		if (client !== this.client) return
		if (energy === null) {
			this.unknownMs += LISTEN_INTERVAL_MS
			// No sound energy yet, or ever in some browsers: trust the connection, but keep listening.
			if (this.unknownMs >= MAX_UNKNOWN_MS) this.setPlaying(true)
		} else {
			this.unknownMs = 0
			if (energy > this.energy) {
				this.energy = energy
				this.silentMs = 0
				this.setPlaying(true)
			} else {
				this.silentMs += LISTEN_INTERVAL_MS
				if (this.silentMs >= MAX_SILENCE_MS) this.setPlaying(false)
			}
		}
		this.listenTimer = this.timers.set(() => this.listen(client), LISTEN_INTERVAL_MS)
	}

	setPlaying(isPlaying) {
		if (this.isPlaying === isPlaying) return
		this.isPlaying = isPlaying
		if (isPlaying) this.onPlaying()
		else this.onWaiting()
	}

	retry() {
		this.dropClient()
		this.setPlaying(false)
		if (this.isStopped) return
		const delay = RETRY_DELAYS_MS[Math.min(this.failures, RETRY_DELAYS_MS.length - 1)]
		this.failures++
		this.schedule(() => this.connect(), delay)
	}

	dropClient() {
		const client = this.client
		this.client = null
		if (this.listenTimer !== null) this.timers.clear(this.listenTimer)
		this.listenTimer = null
		this.energy = 0
		this.silentMs = 0
		this.unknownMs = 0
		client?.disconnect()
	}

	schedule(callback, delay) {
		this.clearTimer()
		this.timer = this.timers.set(callback, delay)
	}

	clearTimer() {
		if (this.timer !== null) this.timers.clear(this.timer)
		this.timer = null
	}
}
