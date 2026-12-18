export class AudioScheduler {
	constructor() {
		this.context = null
		this.gain = null
		this.nextStartTime = 0
		this.sources = new Set()
		this.pending = Promise.resolve()
		this.generation = 0
		this.destroyed = false
		this.paused = false
	}

	schedule(audioBuffer) {
		const generation = this.generation
		const task = this.pending.then(() => this.scheduleBuffer(audioBuffer, generation))
		this.pending = task.catch(error => {
			console.error('Failed to decode AI interpretation audio chunk', error)
		})
		return task
	}

	async scheduleBuffer(audioBuffer, generation) {
		if (this.destroyed || generation !== this.generation) return
		const context = this.getContext()
		if (context.state === 'suspended' && !this.paused) {
			await context.resume().catch(error => console.warn('Failed to start AI interpretation audio context', error))
		}
		const decoded = await context.decodeAudioData(audioBuffer.slice(0))
		if (context.state === 'closed' || this.destroyed || generation !== this.generation) return

		const source = context.createBufferSource()
		source.buffer = decoded
		source.connect(this.gain)
		const startAt = Math.max(context.currentTime + 0.03, this.nextStartTime)
		this.nextStartTime = startAt + decoded.duration
		this.sources.add(source)
		source.onended = () => {
			this.sources.delete(source)
			source.disconnect()
		}
		source.start(startAt)
	}

	setVolume(volume) {
		const value = Number(volume)
		this.volume = Number.isFinite(value) ? Math.min(Math.max(value, 0), 1) : 1
		if (this.gain) this.gain.gain.value = this.volume
	}

	resume() {
		this.paused = false
		if (this.context?.state === 'suspended') {
			this.context.resume().catch(error => console.warn('Failed to resume AI interpretation audio', error))
		}
	}

	suspend() {
		this.paused = true
		if (this.context?.state === 'running') {
			this.context.suspend().catch(error => console.warn('Failed to pause AI interpretation audio', error))
		}
	}

	clear() {
		this.generation += 1
		for (const source of this.sources) {
			try {
				source.stop()
			} catch (error) {
				if (error.name !== 'InvalidStateError') console.warn('Failed to stop queued AI interpretation audio', error)
			}
			source.disconnect()
		}
		this.sources.clear()
		this.nextStartTime = this.context?.currentTime || 0
	}

	async destroy() {
		this.destroyed = true
		this.clear()
		if (this.context && this.context.state !== 'closed') {
			await this.context.close()
		}
		this.context = null
		this.gain = null
	}

	getContext() {
		if (!this.context) {
			const AudioContextConstructor = window.AudioContext || window.webkitAudioContext
			if (!AudioContextConstructor) throw new Error('Web Audio API is unavailable')
			this.context = new AudioContextConstructor()
			this.gain = this.context.createGain()
			this.gain.gain.value = this.volume ?? 1
			this.gain.connect(this.context.destination)
		}
		return this.context
	}
}
