/* global WebSocket */
import EventEmitter from 'events'
import ApiError from './ApiError.js'
import {logOperational} from './operationalLog.js'

const defer = function() {
	const deferred = {}
	deferred.promise = new Promise(function(resolve, reject) {
		deferred.resolve = resolve
		deferred.reject = reject
	})
	return deferred
}

class WebSocketClient extends EventEmitter {
	constructor(url, config) {
		super()
		const defaultConfig = {
			pingInterval: 10000,
			joinTimeout: 60000,
			token: null,
			clientId: null,
			inviteToken: null
		}
		this._config = Object.assign(defaultConfig, config)
		this._url = url
		this.socketState = 'closed'
		this._socket = null
		this._retryTimer = null
		this._joinTimeout = null
		this._pingTimeout = null
		this._retryCeiling = 1000
		this._authenticated = false
	}

	connect() {
		if (!this._socket && this._retryTimer === null) this._createSocket()
	}

	reconnect() {
		if (this._socket && !this._authenticated && this._socket.readyState < WebSocket.CLOSING) return
		this._cancelRetry()
		this._closeSocket(new Error('WebSocket connection reconnecting'))
		this._createSocket()
		this.emit('reconnecting')
	}

	close({silent = false} = {}) {
		this._cancelRetry()
		const socket = this._closeSocket(new Error('WebSocket connection closed'))
		if (socket && !silent) this.emit('closed')
	}

	_cancelRetry() {
		clearTimeout(this._retryTimer)
		this._retryTimer = null
	}

	_scheduleRetry() {
		if (this._retryTimer !== null) return
		const ceiling = this._retryCeiling
		const delay = Math.floor(ceiling / 2 * (1 + Math.random()))
		this._retryCeiling = Math.min(ceiling * 2, 16000)
		const timer = setTimeout(() => {
			if (this._retryTimer !== timer || this._socket) return
			this._retryTimer = null
			this._createSocket()
			this.emit('reconnecting')
		}, delay)
		this._retryTimer = timer
	}

	_releaseSocket(error) {
		const socket = this._socket
		this._socket = null
		this.socketState = 'closed'
		this._authenticated = false
		clearTimeout(this._joinTimeout)
		clearTimeout(this._pingTimeout)
		this._joinTimeout = null
		this._pingTimeout = null
		for (const id of Object.keys(this._openRequests ?? {})) {
			this._popPendingRequest(id).deferred.reject(error)
		}
		return socket
	}

	_closeSocket(error) {
		const socket = this._releaseSocket(error)
		if (socket && socket.readyState < WebSocket.CLOSING) {
			try {
				socket.close()
			} catch (err) {
				logOperational({action: 'ws.error', outcome: 'failure', backend: 'live', error_code: 'socket_close_failed'})
			}
		}
		return socket
	}

	call(name, data, opts) {
		// Translate legacy world.* -> event.* for backend
		if (name.startsWith('world.')) {
			name = 'event.' + name.substring('world.'.length)
		}

		const options = {
			timeout: 15000
		}
		Object.assign(options, opts)
		const { id, promise } = this._createRequest()
		const payload = [
			name,
			id,
			data
		]
		const req = this._openRequests[id]
		req.timeout = setTimeout(() => {
			if (this._openRequests[id] === req) {
				const timeoutedRequest = this._popPendingRequest(id)
				timeoutedRequest.deferred.reject(new Error('call timed out'))
				if (name !== 'event.client_log') {
					logOperational({action: 'ws.error', outcome: 'failure', backend: 'live', error_code: 'call_timeout'})
				}
			}
		}, options.timeout)
		try {
			this._send(JSON.stringify(payload))
		} catch (error) {
			if (this._openRequests[id] === req) this._popPendingRequest(id).deferred.reject(error)
		}
		return promise
	}

	// ===========================================================================
	// INTERNALS
	// ===========================================================================
	_createSocket() {
		const socket = new WebSocket(this._url)
		this._socket = socket
		this.socketState = 'connecting'
		this._latestPong = 0
		this._openRequests = {}
		this._nextRequestIndex = 1

		socket.addEventListener('open', () => {
			if (this._socket !== socket) return
			this.socketState = 'open'
			this.emit('open')
			if (this._socket !== socket) return
			logOperational({action: 'ws.connect', outcome: 'success', backend: 'live'})
			this._joinTimeout = setTimeout(() => this._handlePingTimeout(socket), this._config.joinTimeout)
			this._authenticate()
		})

		socket.addEventListener('close', (event) => {
			if (this._socket !== socket) return
			this._releaseSocket(new Error('WebSocket connection closed'))
			this._scheduleRetry()
			if (event.code && event.code !== 1000 && event.code !== 1001) {
				logOperational({action: 'ws.close', outcome: 'failure', backend: 'live', error_code: 'abnormal_close', status: event.code})
			}
			this.emit('closed', event.code)
		})

		socket.addEventListener('message', (event) => {
			if (this._socket !== socket) return
			this._processMessage(event)
		})
	}

	_send(payload) {
		this._socket.send(payload)
		this.emit('log', {
			direction: 'send',
			data: payload
		})
	}

	_authenticate() {
		const payload = {}
		if (this._config.token) {
			payload.token = this._config.token
		}
		if (this._config.clientId) {
			payload.client_id = this._config.clientId
			if (this._config.inviteToken) {
				payload.invite_token = this._config.inviteToken
			}
		}
		payload.is_organizer = Boolean(window.eventyay?.isOrganizerArea)
		this._send(JSON.stringify(['authenticate', payload]))
	}

	_ping(socket) {
		if (this._socket !== socket || socket.readyState !== WebSocket.OPEN) return
		const timestamp = Date.now()
		this._send(JSON.stringify(['ping', timestamp]))
		if (this._socket !== socket) return
		this._pingTimeout = setTimeout(() => {
			if (this._socket !== socket) return
			if (timestamp > this._latestPong) this._handlePingTimeout(socket)
			else this._ping(socket)
		}, this._config.pingInterval)
		this.emit('ping')
	}

	_handlePingTimeout(socket) {
		if (this._socket !== socket || socket.readyState !== WebSocket.OPEN) return
		logOperational({action: 'ws.error', outcome: 'failure', backend: 'live', error_code: 'ping_timeout'})
		socket.close()
	}

	_processMessage(rawMessage) {
		const message = JSON.parse(rawMessage.data)

		// If backend uses event.* translate to world.* for frontend store expecting legacy keys
		if (typeof message[0] === 'string' && message[0].startsWith('event.')) {
			message[0] = 'world.' + message[0].substring('event.'.length)
		}
		// Special case: initial authenticated payload contains event.config key
		if (message[0] === 'authenticated' && message[1] && message[1]['event.config'] && !message[1]['world.config']) {
			message[1]['world.config'] = message[1]['event.config']
		}

		const actionHandlers = {
			error: this._handleError.bind(this),
			success: this._handleCallSuccess.bind(this),
			pong: this._handlePong.bind(this),
			'connection.reload': this._handleReload.bind(this),
			authenticated: this._handleJoined.bind(this)
		}
		if (actionHandlers[message[0]] === undefined) {
			this.emit('message', message)
		} else {
			actionHandlers[message[0]](message)
		}
		this.emit('log', {
			direction: 'receive',
			data: rawMessage.data
		})
	}

	// request - response promise matching
	_createRequest(callback) {
		const id = this._nextRequestIndex++
		const deferred = defer()
		this._openRequests[id] = { deferred, callback }
		return { id, promise: deferred.promise }
	}

	_popPendingRequest(id) {
		const req = this._openRequests[id]
		delete this._openRequests[id]
		if (req?.timeout) {
			clearTimeout(req.timeout)
			req.timeout = null
		}
		return req
	}

	_handleError(message) {
		const error = message[message.length - 1]
		const req = this._popPendingRequest(message[1])
		if (req) req.deferred.reject(new ApiError(error))
		// A server replacement can arrive with the ID of an unrelated request.
		if (!req || error?.code === 'connection.replaced') this.emit('error', error)
	}

	_handleCallSuccess(message) {
		const req = this._popPendingRequest(message[1])
		if (req === null || req === undefined) {
			this.emit('warning', `no saved request with id: ${message[1]}`)
		} else {
			if (req.callback) {
				req.callback(message[2], req.deferred)
			} else {
				req.deferred.resolve(message[2])
			}
		}
	}

	_handleReload(message) {
		this.close()
		location.reload()
	}

	_handlePong() {
		this._latestPong = Date.now()
		this.emit('pong')
	}

	_handleJoined(message) {
		if (this._authenticated) return
		const socket = this._socket
		this._authenticated = true
		this._retryCeiling = 1000
		clearTimeout(this._joinTimeout)
		this._joinTimeout = null
		this._pingTimeout = setTimeout(() => this._ping(socket), this._config.pingInterval)
		this.emit('joined', message[1])
	}

}

export default WebSocketClient
