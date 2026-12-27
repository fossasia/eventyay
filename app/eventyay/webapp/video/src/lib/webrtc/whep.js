import { rewritePrivateIPsInSdp } from './sdpUtils.js';
import { logOperational } from '../operationalLog.js';

let nativeRTCPeerConnection = null;

function getNativeRTCPeerConnection() {
	if (nativeRTCPeerConnection) return nativeRTCPeerConnection;
	
	const iframe = document.createElement('iframe')
	iframe.style.display = 'none'
	document.body.appendChild(iframe)
	nativeRTCPeerConnection = iframe.contentWindow.RTCPeerConnection || window.RTCPeerConnection
	// Intentionally leaving iframe attached as Chrome prevents creating RTCPeerConnection in detached documents
	return nativeRTCPeerConnection
}

export function normalizeWhepEndpoint(url) {
	if (typeof url !== 'string' || !url.trim()) return url
	try {
		const parsed = new URL(url)
		if (/\/whip(?=\/|$)/.test(parsed.pathname)) {
			parsed.pathname = parsed.pathname.replace(/\/whip(?:\/$|(?=\/|$))/, '/whep')
			return parsed.toString()
		}
		return url
	} catch (e) {
		// Relative endpoints are also accepted; query and fragment values stay intact.
		const pathEnd = url.search(/[?#]/)
		const path = pathEnd < 0 ? url : url.slice(0, pathEnd)
		const suffix = pathEnd < 0 ? '' : url.slice(pathEnd)
		return path.replace(/\/whip(?:\/$|(?=\/|$))/, '/whep') + suffix
	}
}

export class WhepClient {
	constructor(url, audioElement, { onStateChange } = {}) {
		this.url = normalizeWhepEndpoint(url)
		this.audioElement = audioElement
		this.abortController = new AbortController()
		
		const PeerConnectionClass = getNativeRTCPeerConnection()
		this.peerConnection = new PeerConnectionClass()

		this.peerConnection.ontrack = (event) => {
			if (this.audioElement && this.audioElement.srcObject !== event.streams[0]) {
				this.audioElement.srcObject = event.streams[0]
				this.audioElement.play().catch(e => console.warn('WHEP audio play failed:', e))
			}
		}

		this.peerConnection.onconnectionstatechange = () => {
			if (this.peerConnection) onStateChange?.(this.peerConnection.connectionState)
		}

		this.peerConnection.addTransceiver('audio', { direction: 'recvonly' })
	}

	async connect() {
		try {
			const offer = await this.peerConnection.createOffer()
			await this.peerConnection.setLocalDescription(offer)

			// Wait for ICE gathering before sending the SDP
			await new Promise((resolve, reject) => {
				const abortError = new Error('Aborted');
				abortError.name = 'AbortError';
				
				if (this.abortController.signal.aborted) {
					reject(abortError);
					return;
				}
				if (this.peerConnection.iceGatheringState === 'complete') {
					resolve();
					return;
				}
				
				let timeoutId;
				
				const cleanup = () => {
					if (this.peerConnection) {
						this.peerConnection.removeEventListener('icegatheringstatechange', handler);
					}
					this.abortController.signal.removeEventListener('abort', abortHandler);
					clearTimeout(timeoutId);
				};
				
				const handler = () => {
					if (this.peerConnection.iceGatheringState === 'complete') {
						cleanup();
						resolve();
					}
				};
				
				const abortHandler = () => {
					cleanup();
					reject(abortError);
				};
				
				this.peerConnection.addEventListener('icegatheringstatechange', handler);
				this.abortController.signal.addEventListener('abort', abortHandler, { once: true });
				
				timeoutId = setTimeout(() => {
					cleanup();
					resolve();
				}, 500);
			});

			const response = await fetch(this.url, {
				method: 'POST',
				headers: {
					'Content-Type': 'application/sdp'
				},
				body: this.peerConnection.localDescription.sdp,
				signal: this.abortController.signal
			})

			if (!response.ok) {
				const error = new Error(`WHEP endpoint returned ${response.status}`)
				error.isOffAir = response.status === 404
				throw error
			}

			const originalAnswerSdp = await response.text();
			// Rewrite private/local IPs in the SDP answer for local-dev environments
			// where the media server advertises an internal container IP the browser
			// cannot reach.  In production this is a no-op (see sdpUtils.js).
			const answerSdp = rewritePrivateIPsInSdp(originalAnswerSdp, window.location.hostname);

			if (this.abortController.signal.aborted || !this.peerConnection) return;

			await this.peerConnection.setRemoteDescription({
				type: 'answer',
				sdp: answerSdp
			})
		} catch (error) {
			if (error.name === 'AbortError') return;
			// No stream yet is normal before the interpreter goes on air.
			if (!error.isOffAir) logOperational({action: 'whep.connect', outcome: 'failure', backend: 'whep', error_code: 'connect_failed'})
			throw error
		}
	}

	/** Total energy of the sound received so far: it stays the same during silence. `null` while unknown. */
	async soundEnergy() {
		const stats = await this.peerConnection?.getStats()
		for (const report of stats?.values() || []) {
			if (report.type === 'inbound-rtp' && report.kind === 'audio') return report.totalAudioEnergy ?? null
		}
		return null
	}

	disconnect() {
		if (this.abortController) {
			this.abortController.abort()
		}
		if (this.peerConnection) {
			this.peerConnection.close()
			this.peerConnection = null
		}
		if (this.audioElement) {
			this.audioElement.srcObject = null
		}
	}
}
