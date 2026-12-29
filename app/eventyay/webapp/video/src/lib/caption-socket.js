import { reconnectDelay } from './caption-lines.js'

/**
 * Keeps a caption WebSocket open until `stop`: after every close it connects again, waiting longer each
 * time, and at once when the browser is back online.
 *
 * `onAttemptsChange` reports the failed attempts since the last message, as VoxBento accepts the socket
 * before it checks access, so only a message shows that it works.
 */
export class CaptionSocket {
	constructor(url, { onMessage, onClose, onError, onAttemptsChange, createSocket, timers, random, network } = {}) {
		this.url = url
		this.onMessage = onMessage || (() => {})
		this.onClose = onClose || (() => {})
		this.onError = onError || (() => {})
		this.onAttemptsChange = onAttemptsChange || (() => {})
		this.createSocket = createSocket || (socketUrl => new WebSocket(socketUrl))
		this.timers = timers || {
			set: (callback, delay) => setTimeout(callback, delay),
			clear: (id) => clearTimeout(id)
		}
		this.random = random || Math.random
		this.network = network === undefined ? globalThis.window : network
		this.reconnectNow = this.reconnectNow.bind(this)
		this.ws = null
		this.timer = null
		this.attempts = 0
		this.isStopped = false
	}

	start() {
		this.network?.addEventListener('online', this.reconnectNow)
		this.connect()
	}

	stop() {
		this.isStopped = true
		this.network?.removeEventListener('online', this.reconnectNow)
		this.clearTimer()
		const ws = this.ws
		this.ws = null
		if (!ws) return
		ws.onclose = null
		ws.onerror = null
		ws.onmessage = null
		ws.close()
	}

	reconnectNow() {
		if (!this.isStopped && !this.ws) this.connect()
	}

	connect() {
		this.clearTimer()
		const ws = this.createSocket(this.url)
		this.ws = ws
		ws.onmessage = (event) => {
			this.setAttempts(0)
			this.onMessage(event)
		}
		ws.onclose = () => {
			if (ws !== this.ws) return
			this.ws = null
			this.onClose()
			this.retry()
		}
		ws.onerror = () => {
			this.onError()
			ws.close()
		}
	}

	retry() {
		if (this.isStopped) return
		this.timer = this.timers.set(() => this.connect(), reconnectDelay(this.attempts, this.random))
		this.setAttempts(this.attempts + 1)
	}

	setAttempts(attempts) {
		if (this.attempts === attempts) return
		this.attempts = attempts
		this.onAttemptsChange(attempts)
	}

	clearTimer() {
		if (this.timer !== null) this.timers.clear(this.timer)
		this.timer = null
	}
}
