import { reconnectDelay } from './caption-lines.js'

// The token endpoint returns destinations built by the plugin for the requested room.
// A stream URL from the room or its schedule alone is never an authorization to send credentials.
function authorizedUrl(url, access) {
	if (typeof access?.token !== 'string' || !access.token.trim()) return null
	if (!Array.isArray(access.caption_ws_urls) || !access.caption_ws_urls.includes(url)) return null
	const target = new URL(url)
	const local = target.protocol === 'ws:' && ['localhost', '127.0.0.1'].includes(target.hostname)
	if ((!local && target.protocol !== 'wss:') || target.username || target.password) return null
	target.searchParams.set('token', access.token)
	return target.href
}

/**
 * Keeps a caption WebSocket open until `stop`. Network interruptions back off and retry.
 * Consecutive access refusals get one authenticated retry.
 *
 * `onAttemptsChange` reports the failed attempts since the last message, as VoxBento accepts the socket
 * before it checks access, so only a message shows that it works.
 */
export class CaptionSocket {
	constructor(url, {
		onMessage, onClose, onError, onAttemptsChange, getListenerAccess, onAccessDenied,
		createSocket, timers, random, network
	} = {}) {
		this.publicUrl = url
		this.url = url
		this.getListenerAccess = getListenerAccess
		this.onAccessDenied = onAccessDenied || (() => {})
		this.authorizing = false
		this.triedAccess = false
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
		if (!this.isStopped && !this.ws && !this.authorizing) this.connect()
	}

	connect() {
		this.clearTimer()
		const ws = this.createSocket(this.url)
		this.ws = ws
		ws.onmessage = (event) => {
			this.triedAccess = false
			this.setAttempts(0)
			this.onMessage(event)
		}
		ws.onclose = (event) => {
			if (ws !== this.ws) return
			this.ws = null
			this.onClose()
			if (event?.code === 4001 || event?.code === 4003) {
				this.handleDenial(event.code)
				return
			}
			// An idle booth may send nothing before the connection drops and its token expires.
			this.triedAccess = false
			this.retry()
		}
		ws.onerror = () => {
			this.onError()
			ws.close()
		}
	}

	async handleDenial(code) {
		// 4001 can mean a missing or expired token. A new token cannot fix 4003 (wrong event or room).
		if (code === 4001 && this.getListenerAccess && !this.triedAccess) {
			this.authorizing = true
			this.triedAccess = true
			let next
			try {
				next = authorizedUrl(this.publicUrl, await this.getListenerAccess())
			} catch {
				this.onError()
			} finally {
				this.authorizing = false
			}
			if (this.isStopped) return
			if (next) {
				this.url = next
				this.connect()
				return
			}
		}
		this.stop()
		this.onAccessDenied()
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
