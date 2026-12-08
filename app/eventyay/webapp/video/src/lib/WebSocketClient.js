/* global WebSocket */
import EventEmitter from 'events'
import ApiError from './ApiError'
import {logOperational} from './operationalLog'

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
			reconnectDelay: 1000,
			token: null,
			clientId: null,
			inviteToken: null
		}
		this._config = Object.assign(defaultConfig, config)
		this._url = url
		this._autoReconnect = true
	}

	pauseAutoReconnect() {
		this._autoReconnect = false
		if (this._reconnectTimeout) {
			clearTimeout(this._reconnectTimeout)
			this._reconnectTimeout = null
		}
	}

	resumeAutoReconnect() {
		this._autoReconnect = true
	}

	connect() {
		this._normalClose = false
		this._createSocket()
	}

	reconnect() {
		if (this._reconnectInFlight) return false
		this._reconnectInFlight = true
		this._normalClose = false
		this._autoReconnect = false
		if (this._reconnectTimeout) {
			clearTimeout(this._reconnectTimeout)
			this._reconnectTimeout = null
		}
		if (this._joinTimeout) {
			clearTimeout(this._joinTimeout)
			this._joinTimeout = null
		}
		if (this._socket && this._socket.readyState !== WebSocket.CLOSED) {
			const oldSocket = this._socket
			try {
				oldSocket.close()
			} catch (err) {
				logOperational({action: 'ws.error', outcome: 'failure', backend: 'live', error_code: 'socket_close_failed'})
			}
		}
		if (this._openRequests) {
			for (const id of Object.keys(this._openRequests)) {
				const req = this._openRequests[id]
				delete this._openRequests[id]
				if (!req) continue
				if (req.timeout) clearTimeout(req.timeout)
				req.deferred?.reject(new Error('WebSocket connection reconnecting'))
			}
		}
		this.emit('reconnecting')
		this._createSocket()
		this._reconnectInFlight = true
		return true
	}

	close() {
		this._normalClose = true
		if (this._reconnectTimeout) {
			clearTimeout(this._reconnectTimeout)
			this._reconnectTimeout = null
		}
		if (this._socket) {
			this._socket.close()
		}
		clearTimeout(this._joinTimeout)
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
		this._send(JSON.stringify(payload))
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
		return promise
	}

	// ===========================================================================
	// INTERNALS
	// ===========================================================================
	_createSocket() {
		const socket = new WebSocket(this._url)
		this._socket = socket
		this.socketState = 'connecting' // 'closed', 'open', 'connecting'
		this._pingState = {
			latestPong: 0
		}
		this._normalClose = false
		socket.addEventListener('open', () => {
			if (this._socket !== socket) return
			this.emit('open')
			this.socketState = 'open'
			logOperational({action: 'ws.connect', outcome: 'success', backend: 'live'})
			this._authenticate()
			this._joinTimeout = setTimeout(() => {
				this._handlePingTimeout()
			}, this._config.joinTimeout)
		})

		socket.addEventListener('close', (event) => {
			if (this._socket !== socket) return
			this._reconnectInFlight = false
			this.socketState = 'closed'
			this.emit('closed', event.code)
			if (event.code && event.code !== 1000 && event.code !== 1001) {
				logOperational({action: 'ws.close', outcome: 'failure', backend: 'live', error_code: 'abnormal_close', status: event.code})
			}
			if (this._openRequests) {
				for (const id of Object.keys(this._openRequests)) {
					const req = this._openRequests[id]
					delete this._openRequests[id]
					if (!req) continue
					if (req.timeout) clearTimeout(req.timeout)
					req.deferred?.reject(new Error('WebSocket connection closed'))
				}
			}
			if (!this._normalClose && this._autoReconnect) {
				if (this._reconnectTimeout) clearTimeout(this._reconnectTimeout)
				this._reconnectTimeout = setTimeout(() => {
					this._reconnectTimeout = null
					this.emit('reconnecting')
					this._createSocket()
				}, this._config.reconnectDelay)
			}
		})
		socket.addEventListener('message', (event) => {
			if (this._socket !== socket) return
			this._processMessage(event)
		})
		this._openRequests = {} // save deferred promises from requests waiting for reponse
		this._nextRequestIndex = 1 // autoincremented message id
		if (this._joinTimeout) {
			clearTimeout(this._joinTimeout)
			this._joinTimeout = null
		}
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

	_ping(starterSocket) { // we need a ref to the socket to detect reconnects and stop the old ping loop
		if (this._socket.readyState !== 1) return
		const timestamp = Date.now()
		const payload = [
			'ping',
			timestamp
		]
		this._send(JSON.stringify(payload))
		this.emit('ping')
		setTimeout(() => {
			if (this._socket.readyState !== 1 || this._socket !== starterSocket) return // looping on old socket, abort
			if (timestamp > this._pingState.latestPong) // we received no pong after the last ping
				this._handlePingTimeout()
			else this._ping(starterSocket)
		}, this._config.pingInterval)
	}

	_handlePingTimeout() {
		this._socket.close()
		this.emit('closed')
		logOperational({action: 'ws.error', outcome: 'failure', backend: 'live', error_code: 'ping_timeout'})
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
		const req = this._popPendingRequest(message[1])
		if (req === null || req === undefined) {
			this.emit('error', message[message.length - 1])
		} else {
			req.deferred.reject(new ApiError(message[2]))
		}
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

	_handlePong(message) {
		this.emit('pong')
		this._pingState.latestPong = Date.now()
	}

	_handleJoined(message) {
		clearTimeout(this._joinTimeout)
		this._joinTimeout = null
		this._reconnectInFlight = false
		this.emit('joined', message[1])
		// start pinging
		const socket = this._socket
		setTimeout(() => {
			if (socket === this._socket) this._ping(socket)
		}, this._config.pingInterval)
	}

	_handleJoinError(message) {
		clearTimeout(this._joinTimeout)
		this._joinTimeout = null
		this.emit('error', message[1].error)
	}
}

export default WebSocketClient
