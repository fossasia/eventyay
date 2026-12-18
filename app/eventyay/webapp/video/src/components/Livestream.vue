<template lang="pug">
.c-livestream(:class="[`size-${size}`, {playing, buffering, seeking, automuted, muted, 'is-offline': offline, 'choosing-level': showLevelChooser, 'choosing-captions': showCaptionsChooser, 'choosing-source': showSourceChooser}]", v-resize-observer="onResize")
	.video-container(ref="videocontainer")
		video(ref="video", style="width:100%;height:100%", @playing="playingVideo", @pause="pausingVideo", @volumechange="onVolumechange")
		.offline(v-if="offline")
			img.offline-image(v-if="module.config.streamOfflineImage || theme.streamOfflineImage", :src="module.config.streamOfflineImage || theme.streamOfflineImage")
			.offline-message(v-else) {{ $t('Stream offline') }}
		.controls(v-if="!offline || hasAlternativeStreams", @click="toggleVideo")
			.automuted-unmute(v-if="!offline && automuted")
				span.mdi.mdi-volume-off
				span {{ $t('Tap to unmute') }}
			.big-button.mdi.mdi-play(v-if="!offline && !playing")
			bunt-progress-circular(v-if="(buffering || seeking) && !offline && !playing", size="small")
			.bottom-controls(@click.stop="")
				.progress-hover(v-if="!offline && seekable", ref="progress", @pointerdown="onProgressPointerdown", @pointermove="onProgressPointermove", @pointerup="onProgressPointerup", @pointercancel="onProgressPointerup", :style="progressStyles.play")
					.progress
						.load-progress(v-for="load of progressStyles.load", :style="load")
						.play-progress
					.progress-indicator
					.time(:style="{'--hovered-progress': hoveredProgress}") {{ formatTime(hoveredTime) }}
				bunt-icon-button#btn-play(v-if="!offline", @click="toggleVideo") {{ playing ? 'pause' : 'play' }}
				.live-indicator(v-if="!offline && isLive") {{ $t('live') }}
				.buffer
				.interpretation-indicator(v-if="!offline && hasActiveInterpretation", :title="$t('Main stream muted (interpretation active)')")
					span.mdi.mdi-volume-off
					span {{ $t('Interpretation Active') }}
				bunt-icon-button(v-if="hasAlternativeStreams", @click="showSourceChooser = !showSourceChooser") movie
				bunt-icon-button(v-if="!offline && textTracks.length > 0", @click="toggleCaptions") {{ textTracks.some(t => t.mode === 'showing') ? 'closed-caption' : 'closed-caption-outline' }}
				bunt-icon-button(v-else-if="!offline && module.config.subtitle_url", @click="openExternalSubtitles") closed-caption-outline
				bunt-icon-button(v-if="!offline", @click="showLevelChooser = !showLevelChooser") {{ levelIcon }}
				bunt-icon-button(v-if="!offline && !hasActiveInterpretation", @click="toggleVolume") {{ muted || volume === 0 ? 'volume_off' : 'volume_high' }}
				input.volume-slider(v-if="!offline && !hasActiveInterpretation", type="range", step="any", min="0", max="1", :aria-label="$t('Volume')", :value="volume", @input="onVolumeSlider", :style="{'--volume': volume}")
				bunt-icon-button(v-if="!offline", @click="toggleFullscreen") {{ fullscreen ? 'fullscreen-exit' : 'fullscreen' }}
			.source-chooser(v-if="showSourceChooser", @click.stop="")
				.source(@click="chooseSource(null)", :class="{chosen: !chosenAlternative}") {{ $t('Default') }}
				.source(v-for="a in module.config.alternatives", :class="{chosen: a.label === chosenAlternative}", @click="chooseSource(a)") {{ a.label }}
			.caption-chooser(v-if="showCaptionsChooser", @click.stop="")
				.track(@click="chooseTextTrack(null)", :class="{chosen: !textTracks.some(t => t.mode === 'showing')}") {{ $t('Off') }}
				.track(v-for="track of textTracks", :class="{chosen: track.mode === 'showing'}", @click="chooseTextTrack(track)") {{ track.label }}
			.level-chooser(v-if="showLevelChooser", @click.stop="")
				.level(@click="chooseLevel(null)", :class="{chosen: !manualLevel}") {{ $t('Auto') }}
				.level(v-for="level of levels", :class="{chosen: level === manualLevel, auto: level === autoLevel}", @click="chooseLevel(level)") {{ level.height + 'p' }}
</template>
<script>
// TODO
// - show controls based on mouse move time
// - backdrop controls with black for contrast on white
// - add blocking backdrop on level chooser
import { mapState } from 'vuex'
import Hls from 'hls.js'
import mux from 'mux-embed'
import config from 'config'
import theme from 'theme'
import { getStagePlaybackMode, PLAYBACK_MODE_SCHEDULE_DRIVEN, STREAM_TYPE_HLS, shouldAutoStartStream } from 'lib/stage-streams'
import {logOperational} from 'lib/operationalLog'

const RETRY_INTERVAL = 5000
// TODO look at capLevelToPlayerSize
const HLS_DEFAULT_CONFIG = {
	// never fall behind live edge
	liveBackBufferLength: 0, // DEPRECATED
	liveSyncDurationCount: 3,
	liveMaxLatencyDurationCount: 5,
	fragLoadingMaxRetry: Infinity,
	fragLoadingMaxRetryTimeout: 5000,
	levelLoadingMaxRetry: Infinity,
	levelLoadingMaxRetryTimeout: 5000,
	manifestLoadingMaxRetry: Infinity,
	manifestLoadingMaxRetryTimeout: 5000
}

const createPlayerState = (buffering = true) => ({
	isLive: null,
	buffering,
	seeking: false,
	currentTime: 0,
	duration: 0,
	bufferedRanges: null,
	hoveredProgress: null,
	levels: null,
	autoLevel: null,
	manualLevel: null,
	showLevelChooser: false,
	textTracks: [],
	showCaptionsChooser: false
})

export default {
	components: {},
	emits: ['playback-state-changed'],
	props: {
		room: {
			type: Object,
			required: true
		},
		module: {
			type: Object,
			required: true
		},
		size: {
			type: String, // 'normal', 'tiny'
			default: 'normal'
		},
		onlyLive: {
			type: Boolean,
			default: false
		}
	},
	data() {
		return {
			theme,
			playing: true,
			playbackRequested: true,
			offline: false,
			fullscreen: false,
			volume: 1,
			muted: false,
			automuted: false,
			...createPlayerState(),
			// Alternative sources
			showSourceChooser: false,
			chosenAlternative: null,
			nativeMetadataHandler: null,
			retryTimers: new Set()
		}
	},
	computed: {
		...mapState(['streamingRoom']),
		hasActiveInterpretation() {
			if (!this.room?.id) return false
			const interpretation = this.$store.state.interpretationStreamsByRoom?.[this.room.id]
			return Boolean(interpretation?.url || interpretation?.tts_ws_url || interpretation?.whep_url || interpretation?.whip_url)
		},
		seekable() {
			return this.isLive === false || config.seekableLiveStreams
		},
		progressStyles() {
			return {
				play: {
					'--play-progress': this.currentTime / this.duration
				},
				load: this.bufferedRanges?.map(range => ({
					'--load-start': range.start / this.duration,
					'--load-length': (range.end - range.start) / this.duration
				}))
			}
		},
		hoveredTime() {
			return this.hoveredProgress * this.duration
		},
		levelIcon() {
			const level = this.manualLevel || this.autoLevel
			if (!level || level.height < 480) return 'quality-low'
			if (level.height < 720) return 'quality-medium'
			return 'quality-high'
		},
		hlsUrl() {
			const isScheduleDriven = getStagePlaybackMode(this.module) === PLAYBACK_MODE_SCHEDULE_DRIVEN
			if (isScheduleDriven && this.room?.currentStream?.url && this.room.currentStream.stream_type === STREAM_TYPE_HLS) {
				return this.room.currentStream.url
			}
			if (isScheduleDriven) return null

			if (this.chosenAlternative) {
				const alternative = (this.module.config.alternatives || []).find((a) => a.label === this.chosenAlternative)
				if (alternative && alternative.hls_url) {
					return alternative.hls_url
				}
			}
			return this.module.config?.hls_url || null
		},
		hasAlternativeStreams() {
			return this.module.config.alternatives?.length > 0
		},
		streamAutoStart() {
			return shouldAutoStartStream(this.module?.config, this.room?.currentStream)
		}
	},
	watch: {
		hlsUrl: 'initializePlayer',
		'room.currentStream': {
			handler(newStream, oldStream) {
				const newId = newStream?.id ?? null
				const oldId = oldStream?.id ?? null
				const newUrl = newStream?.url ?? null
				const oldUrl = oldStream?.url ?? null
				if (newId !== oldId || newUrl !== oldUrl) {
					if (newStream && newStream.stream_type === STREAM_TYPE_HLS) {
						this.offline = false
						const shouldAutoStart = shouldAutoStartStream(this.module?.config, newStream)
						this.playing = shouldAutoStart
						this.playbackRequested = shouldAutoStart
					}
					this.$nextTick(() => {
						this.initializePlayer()
					})
				}
			},
			deep: true,
			immediate: false
		}
	},
	created() {
		const shouldAutoStart = this.streamAutoStart
		this.playing = shouldAutoStart
		this.playbackRequested = shouldAutoStart
		if (localStorage[`livestream.native.alternative:${this.room.id}`]) {
			this.chosenAlternative = localStorage[`livestream.native.alternative:${this.room.id}`]
		}
	},
	async mounted() {
		document.addEventListener('fullscreenchange', this.onFullscreenchange)
		this.$refs.video.addEventListener('durationchange', this.onDurationchange)
		this.$refs.video.addEventListener('progress', this.onProgress)
		this.$refs.video.addEventListener('timeupdate', this.onTimeupdate)
		this.$refs.video.addEventListener('seeking', this.onSeeking)
		this.$refs.video.addEventListener('seeked', this.onSeeked)
		this.$refs.video.addEventListener('ended', this.onEnded)
		this.$refs.video.textTracks.addEventListener('addtrack', this.onTextTracksChanged)
		this.$refs.video.textTracks.addEventListener('change', this.onTextTracksChanged)
		this.$refs.video.textTracks.addEventListener('removetrack', this.onTextTracksChanged)
		await this.$nextTick()
		this.initializePlayer()
	},
	beforeUnmount() {
		this.destroyPlayer()
		document.removeEventListener('fullscreenchange', this.onFullscreenchange)
		this.$refs.video.textTracks.removeEventListener('addtrack', this.onTextTracksChanged)
		this.$refs.video.textTracks.removeEventListener('change', this.onTextTracksChanged)
		this.$refs.video.textTracks.removeEventListener('removetrack', this.onTextTracksChanged)
	},
	methods: {
		destroyPlayer() {
			for (const timer of this.retryTimers) {
				clearTimeout(timer)
			}
			this.retryTimers.clear()
			const player = this.player
			this.player = null
			player?.destroy()

			const video = this.$refs.video
			if (video) {
				if (this.nativeMetadataHandler) {
					video.removeEventListener('loadedmetadata', this.nativeMetadataHandler)
				}
				video.pause()
				video.removeAttribute('src')
				video.load()
			}
			this.nativeMetadataHandler = null
			Object.assign(this, createPlayerState(false))
		},
		scheduleRetry(player, callback, delay) {
			const timer = setTimeout(() => {
				this.retryTimers.delete(timer)
				if (this.player === player) {
					callback()
				}
			}, delay)
			this.retryTimers.add(timer)
		},
		initializePlayer() {
			const url = this.hlsUrl
			const shouldPlay = this.playbackRequested
			this.destroyPlayer()
			const video = this.$refs.video

			if (!url || (typeof url === 'string' && url.trim() === '')) {
				this.offline = true
				return
			}
			this.buffering = true
			const start = async() => {
				this.offline = false
				this.buffering = false
				if (this.module?.config?.startMuted || this.room?.currentStream?.config?.startMuted) {
					video.muted = true
				}
				if (!shouldPlay) return
				try {
					await video.play()
				} catch (e) {
					video.muted = true
					this.automuted = true
					video.play()
				}
				this.onVolumechange()
			}
			if (Hls.isSupported()) {
				const hlsConfig = Object.assign({}, HLS_DEFAULT_CONFIG, config.video_player?.['hls.js'], {
					autoStartLoad: shouldPlay
				})
				const player = new Hls(hlsConfig)
				let started = false
				player.attachMedia(video)
				this.player = player
				const load = () => {
					if (this.hlsUrl) {
						player.loadSource(this.hlsUrl)
					}
				}
				player.on(Hls.Events.MEDIA_ATTACHED, () => {
					load()
				})
				player.on(Hls.Events.MANIFEST_PARSED, async(event, data) => {
					if (data.levels[0].height) {
						this.levels = data.levels.map((level, index) => ({...level, index})).sort((a, b) => b.height - a.height)
					}
					start()
					started = true
				})

				player.on(Hls.Events.LEVEL_LOADED, (event, data) => {
					this.isLive = data.details.live
					if (!data.details.live && this.onlyLive) {
						this.destroyPlayer()
						this.offline = true
					}
				})

				player.on(Hls.Events.LEVEL_SWITCHED, (event, data) => {
					if (!this.levels) return
					this.autoLevel = this.levels.find(level => level.index === data.level)
				})

				player.on(Hls.Events.ERROR, (event, data) => {
					if (data.details === Hls.ErrorDetails.BUFFER_STALLED_ERROR) {
						this.buffering = true
					} else if ([Hls.ErrorDetails.MANIFEST_LOAD_ERROR, Hls.ErrorDetails.LEVEL_LOAD_ERROR].includes(data.details)) {
						logOperational({action: 'hls.error', outcome: 'failure', backend: 'hls', error_code: data.details === Hls.ErrorDetails.MANIFEST_LOAD_ERROR ? 'manifest_load' : 'level_load', status: data.response?.code})
						if (!started) {
							this.offline = true
							this.scheduleRetry(player, load, RETRY_INTERVAL)
						} else if (data.response.code === 404) {
							this.initializePlayer()
						}
					} else if (data.type === Hls.ErrorTypes.NETWORK_ERROR) {
						logOperational({action: 'hls.error', outcome: 'failure', backend: 'hls', error_code: 'network_error'})
						this.buffering = true
						this.scheduleRetry(player, () => player.startLoad(), 250)
					}
				})

				player.on(Hls.Events.FRAG_BUFFERED, () => {
					this.buffering = false
				})
			} else if (video.canPlayType('application/vnd.apple.mpegurl')) {
				if (this.hlsUrl) {
					video.src = this.hlsUrl
					this.nativeMetadataHandler = () => {
						start()
					}
					video.addEventListener('loadedmetadata', this.nativeMetadataHandler, {once: true})
				}
			}
			if (this.$features.enabled('muxdata') && (this.module.config.mux_env_key || config.mux?.env_key)) {
				// TODO late load the module
				mux.monitor(video, {
					debug: false,
					hlsjs: this.player,
					Hls,
					data: {
						env_key: this.module.config.mux_env_key || config.mux.env_key,
						// Metadata
						player_name: 'Livestream Module',
						player_init_time: Date.now(),
						video_id: this.hlsUrl,
						video_title: this.room.name,
						video_stream_type: 'live'
					}
				})
			}
		},
		toggleVideo() {
			if (this.offline) return
			if (this.automuted) {
				this.toggleVolume()
				if (!this.$refs.video.paused) return
			}
			if (this.$refs.video.paused) {
				this.playbackRequested = true
				this.$refs.video.play()
				this.player?.startLoad()
				// force live edge after unpausing
				// TODO make this less yarring
				if (this.$refs.video.buffered?.length > 0) {
					this.$refs.video.currentTime = this.$refs.video.buffered.end(this.$refs.video.buffered.length - 1)
				}
			} else {
				this.playbackRequested = false
				this.$refs.video.pause()
				this.player?.stopLoad()
			}
		},
		chooseLevel(level) {
			this.manualLevel = level
			this.player.loadLevel = level?.index ?? -1
			this.showLevelChooser = false
		},
		chooseSource(source) {
			this.chosenAlternative = source?.label
			if (source) {
				localStorage[`livestream.native.alternative:${this.room.id}`] = source?.label
			} else {
				localStorage.removeItem(`livestream.native.alternative:${this.room.id}`)
			}
			this.showSourceChooser = false
		},
		toggleCaptions() {
			if (this.$refs.video.textTracks.length === 1) {
				const t = this.$refs.video.textTracks[0]
				t.mode = t.mode === 'showing' ? 'hidden' : 'showing'
			} else {
				// multiple tracks: allow to choose which one
				this.showCaptionsChooser = true
			}
		},
		chooseTextTrack(track) {
			for (let i = 0; i < this.$refs.video.textTracks.length; i++) { // TextTrackList.forEach not supported in all browsers
				const t = this.$refs.video.textTracks[i]
				if (track !== null && t.label === track.label) {
					t.mode = 'showing'
				} else {
					t.mode = 'hidden'
				}
			}
			this.onTextTracksChanged()
			this.showCaptionsChooser = false
		},
		toggleVolume() {
			this.automuted = false
			this.$refs.video.muted = !this.muted
		},
		onVolumeSlider(event) {
			this.$refs.video.volume = event.target.value
			this.volume = event.target.value
		},
		toggleFullscreen() {
			if (document.fullscreenElement) {
				document.exitFullscreen()
			} else {
				this.$refs.videocontainer.requestFullscreen()
			}
		},
		openExternalSubtitles() {
			window.open(this.module.config.subtitle_url, 'subtitles', 'width=600,height=400,toolbar=no,menubar=no,location=yes,status=yes,resizable=yes,scrollbars=yes')
		},
		onTextTracksChanged() {
			const newList = []
			for (let i = 0; i < this.$refs.video.textTracks.length; i++) { // TextTrackList.forEach not supported in all browsers
				const t = this.$refs.video.textTracks[i]
				if (t.kind === 'captions' || t.kind === 'subtitles') {
					newList.push({
						label: t.label,
						language: t.language,
						mode: t.mode
					})
				}
			}
			this.textTracks = newList
		},
		onVolumechange() {
			if (!this.$refs.video) return
			if (this.$refs.video.muted) {
				this.volume = 0
				this.muted = true
			} else {
				this.volume = this.$refs.video.volume
				this.muted = false
			}
		},
		onDurationchange() {
			if (!this.$refs.video) return
			this.duration = this.$refs.video.duration
		},
		onProgress() {
			if (!this.$refs.video) return
			this.bufferedRanges = []
			for (let i = 0; i < this.$refs.video.buffered.length; i++) {
				this.bufferedRanges.push({
					start: this.$refs.video.buffered.start(i),
					end: this.$refs.video.buffered.end(i)
				})
			}
		},
		onTimeupdate() {
			if (!this.$refs.video) return
			this.currentTime = this.$refs.video.currentTime
		},
		onSeeking() {
			this.seeking = true
		},
		onSeeked() {
			this.seeking = false
		},
		onEnded() {
			this.destroyPlayer()
			this.offline = true
		},
		onFullscreenchange() {
			this.fullscreen = !!document.fullscreenElement
		},
		playingVideo() {
			this.playing = true
			this.$emit('playback-state-changed', true)
		},
		pausingVideo() {
			this.playing = false
			this.$emit('playback-state-changed', false)
		},
		onProgressPointerdown(event) {
			this.$refs.progress.setPointerCapture(event.pointerId)
			this.mouseSeeking = true
			this.$refs.video.currentTime = this.hoveredProgress * this.duration
			// TODO respect video.seekable?
			// TODO show pos to seek
		},
		onProgressPointermove(event) {
			const el = this.$refs.progress
			const rect = el.getBoundingClientRect() // TODO probably killing performance
			this.hoveredProgress = Math.min(Math.max(0, (event.clientX - (rect.x + 16)) / (rect.width - 32)), 1)
			if (this.mouseSeeking) {
				this.$refs.video.currentTime = this.hoveredProgress * this.duration
			}
		},
		onProgressPointerup(event) {
			this.mouseSeeking = false
			this.$refs.progress.releasePointerCapture(event.pointerId)
		},
		onResize(event) {
			this.totalWidth = event[event.length - 1].contentRect.width
		},
		formatTime(s) {
			let prefix = ''
			if (this.isLive) {
				s = Math.abs(s - this.duration)
				prefix = '-'
			}
			const seconds = Math.floor(s % 60)
			const minutes = Math.floor((s / 60) % 60)
			const hours = Math.floor(s / 60 / 60)
			if (hours) {
				return `${prefix}${hours}:${String(minutes).padStart(2, '0')}:${String(seconds).padStart(2, '0')}`
			} else {
				return `${prefix}${minutes}:${String(seconds).padStart(2, '0')}`
			}
		}
	}
}
</script>
<style lang="stylus">
.c-livestream
	flex: auto
	display: flex
	flex-direction: column
	min-height: 0
	height: 100%
	background-color: $clr-black
	position: relative
	overflow: hidden
	> .mdi
		color: $clr-primary-text-dark
		position: absolute
		top: 4px
		right: 4px
		z-index: 10
		cursor: pointer
		font-size: 18px
		opacity: 0
		transition: opacity .3s ease
	.video-container
		flex: auto
		min-height: 0
		height: 100%	/* required by Safari */
		video
			width: 100%
			height: 100%
			object-fit: contain
			background-color: $clr-black
	.controls
		position: absolute
		top: 0
		left: 0
		right: 0
		bottom: 0
		opacity: 0
		transition: opacity .3s ease
		.automuted-unmute
			display: flex
			align-items: center
			cursor: pointer
			position: absolute
			left: 50%
			top: 64px
			transform: translateX(-50%)
			background-color: $clr-primary-text-light
			color: $clr-primary-text-dark
			padding: 16px 24px
			border-radius: 36px
			font-size: 24px
			font-weight: 600
			.mdi
				margin-right: 16px
				font-size: 32px
				line-height: 32px
		.bunt-progress-circular, .big-button
			position: absolute
			top: 50%
			left: 50%
			transform: translate(-50%, -50%)
			z-index: 50
			pointer-events: none
		.big-button
			cursor: pointer
			height: 15vh
			width: @height
			font-size: @height
			line-height: @height
			padding: 4vh
			background-color: $clr-secondary-text-dark
			color: $clr-primary-text-light
			border-radius: 50%
		.bottom-controls
			position: absolute
			bottom: 0
			width: 100%
			display: flex
			justify-content: flex-end
			align-items: center
			padding: 8px 16px
			box-sizing: border-box
			color: $clr-primary-text-dark
			background: linear-gradient(0deg, rgba(0, 0, 0, 0.8) 0px, rgba(0, 0, 0, 0.35) 60%, rgba(0, 0, 0, 0))
			.progress-hover
				position: absolute
				bottom: 54px
				left: 0
				width: 100%
				height: 16px
				cursor: pointer
				.progress
					position: absolute
					bottom: 0
					left: 16px
					width: calc(100% - 32px)
					height: 5px
					background-color: rgba(255,255,255,.2)
					overflow: hidden
					transition: transform .2s ease
					transform: scaleY(.6)
					.load-progress
						position: absolute
						top: 0
						left: calc(100% * var(--load-start))
						width: calc(100% * var(--load-length))
						height: 100%
						background-color: rgba(255,255,255,.5)
					.play-progress
						position: absolute
						top: 0
						left: 0
						width: calc(100% * var(--play-progress))
						height: 100%
						background-color: var(--clr-primary)
				.progress-indicator
					position: absolute
					left: calc((100% - 32px) * var(--play-progress) + 16px - 6.5px)
					top: 6.5px
					width: 13px
					height: 13px
					border-radius: 50%
					background-color: var(--clr-primary)
					transition: transform .2s ease
					transform: scale(0, 0)
				.time
					width: 64px // TODO less lazy
					text-align: center
					position: absolute
					top: -16px
					left: calc(min(max(0px, (100% - 32px) * var(--hovered-progress) - 16px), 100% - 64px))
					font-size: 14px
					font-weight: 500
					text-shadow: 0 0 4px $clr-primary-text-light
					opacity: 0
					transition: opacity .2s ease
				&:hover
					.progress, .progress-indicator
						transform: none
					.time
						opacity: 1
			.live-indicator
				text-transform: uppercase
				display: flex
				align-items: center
				pointer-events: none
				margin-left: 4px
				&::before
					content: ''
					display: block
					height: 6px
					width: @height
					border-radius: 50%
					background-color: $clr-red
					margin-right: 4px
			.interpretation-indicator
				display: flex
				align-items: center
				gap: 4px
				padding: 4px 8px
				border-radius: 4px
				background-color: rgba(0, 0, 0, 0.4)
				color: $clr-primary-text-dark
				font-size: 12px
				font-weight: 500
				user-select: none
				margin-right: 8px
				.mdi
					font-size: 16px
			.buffer
				flex: auto
			.bunt-icon-button
				color: $clr-primary-text-dark
				height: 42px
				width: @height
				.bunt-icon
					height: 42px
					font-size: 32px
					line-height: @height
			.volume-slider
				cursor: pointer
				width: 100px
				height: 4px
				background: linear-gradient(to right, $clr-primary-text-dark, calc(var(--volume) * 100%), $clr-disabled-text-dark calc(var(--volume) * 100%))
				border-radius: 2px
				appearance: none
				outline: none
				&::-webkit-slider-runnable-track
					appearance: none
				&::-moz-range-track
					appearance: none
				thumb()
					appearance: none
					background-color: $clr-white
					height: 12px
					width: 12px
					border-radius: 50%
				&::-webkit-slider-thumb
					thumb()
				&::-moz-range-thumb
					thumb()
		.level-chooser, .caption-chooser, .source-chooser
			position: absolute
			bottom: 52px
			right: 200px
			display: flex
			flex-direction: column
			width: 92px
			background-color: $clr-secondary-text-light
			&.caption-chooser
				right: 242px
			&.source-chooser
				right: 242px
				text-align: right
				width: auto
				.source
					padding-left: 32px
			.level, .track, .source
				position: relative
				cursor: pointer
				flex: none
				height: 32px
				line-height: @height
				padding: 0 16px
				color: $clr-primary-text-dark
				text-align: right
				&.chosen
					&::after
						content: ''
						position: absolute
						background-color: $clr-primary-text-dark
						left: 10px
						top: 13px
						height: 6px
						width: @height
						border-radius: 50%
				&.auto
					text-decoration: underline
				&:hover
					background-color: rgba(255,255,255,.2)
	.shaka-controls-button-panel > .material-icons
		font-size: 24px
	&:hover, &:not(.playing), &.buffering, &.seeking, &.automuted, &.muted, &.choosing-level, &.choosing-captions, &.choosing-source
		.controls, .mdi
			opacity: 1
	&.is-offline .controls .source-chooser
		right: 16px
	&.size-tiny
		height: 48px
		width: 86px // TODO total guesstimate
		pointer-events: none
		.controls, .mdi
			opacity: 0
	.offline
		position: absolute
		left: 0
		top: 0
		width: 100%
		height: 100%
		display: flex
		justify-content: center
		align-items: center
		background-color: $clr-black
		overflow: hidden
		.offline-message
			font-size: 36px
			color: $clr-primary-text-dark
		.offline-image
			height: 100%
			width: 100%
			object-fit: contain
			background: black
	&.size-tiny .offline
		background-color: $clr-white
		.offline-message
			color: $clr-secondary-text-light
			font-size: 14px
			text-align: center

	+below('m')
		&:not(.playing)
			.big-button
				display: none
			.bottom-controls
				pointer-events: none
				> *:not(#btn-play, .buffer)
					display: none

</style>
