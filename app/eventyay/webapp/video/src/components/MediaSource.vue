<template lang="pug">
teleport(:to="stageTeleportTarget || '#room-manage-player'", :disabled="!embedInStage", defer)
	.c-media-source(ref="mediaRoot", :class="{'in-background': background, 'in-room-manager': inRoomManager, 'is-embedded': embedInStage}")
		transition(name="background-room")
			router-link.background-room(v-if="background && !isVideoCall && !call", :to="backgroundRoomLink")
				.description
					.hint {{ $t('Currently playing') }}
					.room-name(v-if="room", v-html="$emojify(room.name)")
					.room-name(v-else-if="call") {{ $t('Private call') }}
				.global-placeholder
				bunt-icon-button(@click.prevent.stop="$emit('close')") close
		Livestream(v-if="room && shouldUseLivestream", ref="livestream", :room="room", :module="module", :size="background ? 'tiny' : 'normal'", :key="`livestream-${room.id}-${playerEpoch}`", @playback-state-changed="onMainPlayerPlaybackChanged")
		VideoCallFrame(v-else-if="room && isVideoCall", ref="videoCallFrame", :room="room", :module="module", :background="background", :size="background ? 'tiny' : 'normal'", :key="`call-${room.id}-${playerEpoch}`", @close="$emit('close')", @leave="$emit('leave', room)")
		VideoCallFrame(v-else-if="call", ref="channelCallFrame", :call="call", :background="background", :size="background ? 'tiny' : 'normal'", :key="`call-${call.id}-${playerEpoch}`", @close="$emit('close')", @leave="$emit('leave', null)")
		.iframe-consent-gate(v-if="consentBlockedUrl && !background")
			iframe-blocker(:src="consentBlockedUrl", allow="camera *; autoplay *; microphone *; fullscreen *; display-capture *", allowfullscreen, @consent-given="onConsentGiven")
		.iframe-error(v-if="!shouldUseLivestream && !iframeEl && !consentBlockedUrl && (iframeError || iframeOffline)", :class="{background: background, 'size-tiny': background}")
			.offline-card(v-if="iframeOffline")
				.mdi.mdi-video-off-outline
				.offline-title {{ $t('Stream offline') }}
				.offline-subtitle {{ $t('The livestream is currently not broadcasting.') }}
			.error-card(v-else)
				.mdi.mdi-alert-circle-outline
				.error-title {{ $t('Connection Failed') }}
				.error-subtitle {{ iframeError && iframeError.message ? iframeError.message : $t('We could not connect to the video conference server, sorry.') }}
				bunt-button.btn-retry(v-if="!background", @click="retryIframe") {{ $t('Retry Connection') }}
		button.vimeo-chromeless-play-control(
			v-if="showVimeoPlayControl",
			type="button",
			:aria-label="$t('Play video')",
			@click="playVimeoPlayer"
		)
			.play-icon-circle
				.mdi.mdi-play
		iframe#video-player-translation(v-if="languageIframeUrl", ref="translationIframeEl", :src="languageIframeUrl", style="position: absolute; width: 1px; height: 1px; opacity: 0; pointer-events: none;", frameborder="0", gesture="media", allow="autoplay; encrypted-media", referrerpolicy="strict-origin-when-cross-origin", @load="onTranslationIframeLoaded")
		audio(ref="whepAudioEl", autoplay, style="display: none;")
</template>
<script setup>
// TODO functional component?
import { defineAsyncComponent, h, inject, provide, ref, computed, watch, onMounted, onBeforeUnmount, nextTick } from 'vue';
import { translate } from 'i18n';
import { useRoute, useRouter } from 'vue-router';
import { useStore } from 'vuex';
import { isEqual } from 'lodash';
import api from 'lib/api';
import {logOperational} from 'lib/operationalLog';
import { normalizeYoutubeVideoId } from 'lib/validators';
import { isDomainBlocked, getUrlDomain } from 'lib/iframeConsent';
import IframeBlocker from 'components/IframeBlocker';
import { InterpretationAudio } from 'lib/webrtc/interpretation-audio';
import {
	getStagePlaybackMode,
	PLAYBACK_MODE_SCHEDULE_DRIVEN,
	STREAM_TYPE_HLS,
	STREAM_TYPE_VIMEO,
	STREAM_TYPE_YOUTUBE,
	shouldAutoStartStream,
} from 'lib/stage-streams';
import { getVimeoEmbedUrl, parseVimeoUrl } from 'lib/vimeo';
import { isRoomVisibleToAttendee } from 'lib/video-providers';

const PLAYER_LOAD_ATTEMPTS = 3
const retryVideoPlayerKey = Symbol('retryVideoPlayer')

const PlayerLoadError = {
	name: 'PlayerLoadError',
	setup() {
		const retry = inject(retryVideoPlayerKey, null)
		return () => h('div', { class: 'player-load-error', role: 'alert' }, [
			h('p', translate('We could not load the video player.')),
			h('button', {
				type: 'button',
				onClick: () => {
					if (typeof retry === 'function') retry()
				},
			}, translate('Try again')),
		])
	},
}

function loadPlayer(loader, label) {
	return defineAsyncComponent({
		loader: () => loader().catch((error) => {
			console.error('Failed to load video player module', label, error)
			throw error
		}),
		onError(_error, retry, fail, attempts) {
			if (attempts < PLAYER_LOAD_ATTEMPTS) {
				retry()
				return
			}
			fail()
		},
		errorComponent: PlayerLoadError,
	})
}

const Livestream = loadPlayer(() => import('components/Livestream'), 'Livestream')
const VideoCallFrame = loadPlayer(() => import('components/VideoCallFrame'), 'VideoCallFrame')

const props = defineProps({
	room: Object,
	call: Object,
	background: {
		type: Boolean,
		default: false,
	},
});
const emit = defineEmits(['close', 'leave']);
const playerEpoch = ref(0)
provide(retryVideoPlayerKey, () => {
	playerEpoch.value += 1
})

const store = useStore();
const route = useRoute();
const router = useRouter();

const iframeError = ref(null);
const iframeEl = ref(null);
const languageIframeUrl = ref(null);
const isUnmounted = ref(false);
const consentBlockedUrl = ref(null);
const isPlayingTranslationVideo = ref(false);
const activeTranslationVideoId = ref(null);
// Prevents overlapping initializeIframe runs (e.g. store watcher + consent handler)
// from both passing the iframeEl guard before the first await.
let iframeInitInProgress = false;

// WHEP audio client
const whepAudioEl = ref(null);
const translationIframeEl = ref(null);
let interpretationAudio = null;
let interpretationRoomId = null;
// Whether the original was muted before interpretation muted it; null while interpretation leaves it alone.
let originalWasMuted = null;
// The mute state the YouTube player last reported.
let youtubeReportedMuted = null;

// Template refs
const livestream = ref(null);
const janus = ref(null);

// Mapped state/getters
const activeInterpretation = computed(() => {
	if (!props.room?.id) return null;
	return store.state.interpretationStreamsByRoom?.[props.room.id] || store.state.youtubeTranslationsByRoom?.[props.room.id] || null;
});
const interpretationVolume = computed(() => store.state.interpretationVolume ?? 1.0);

watch(interpretationVolume, (vol) => {
	applyInterpretationVolume(vol);
});

function applyInterpretationVolume(vol) {
	const parsed = Number(vol);
	const safe = Number.isFinite(parsed) ? Math.min(Math.max(parsed, 0), 1) : 1;
	if (whepAudioEl.value) {
		whepAudioEl.value.volume = safe;
	}
	const iframe = translationIframeEl.value;
	if (iframe?.contentWindow) {
		try {
			iframe.contentWindow.postMessage(
				JSON.stringify({
					event: 'command',
					func: 'setVolume',
					args: [Math.round(safe * 100)]
				}),
				'*'
			);
		} catch (error) {
			console.warn('Failed to set translation iframe volume:', error);
		}
	}
}
const module = computed(() => {
	if (!props.room) return null;
	return props.room.modules.find((m) =>
		[
			'livestream.native',
			'livestream.youtube',
			'livestream.vimeo',
			'call.bigbluebutton',
			'call.janus',
			'call.zoom',
			'call.jitsi',
			'call.loungemesh',
		].includes(m.type)
	);
});

function getEffectiveStreamAutoStart() {
	return shouldAutoStartStream(module.value?.config, props.room?.currentStream);
}

const mainPlayerPaused = ref(!getEffectiveStreamAutoStart());

const isRoomDisabled = computed(() => {
	if (!props.room) return false;
	if (props.room.is_disabled) return true;
	return !isRoomVisibleToAttendee(props.room, store.state.world?.video_providers);
});

const isLivestreamModule = computed(() => {
	if (isRoomDisabled.value) return false;
	return [
		'livestream.native',
		'livestream.youtube',
		'livestream.vimeo',
	].includes(module.value?.type);
});

const isVideoCall = computed(() => {
	if (isRoomDisabled.value) return false;
	return Boolean(
		props.call ||
		[
			'call.janus',
			'call.jitsi',
			'call.bigbluebutton',
			'call.zoom',
			'call.loungemesh',
		].includes(module.value?.type)
	);
});

const isScheduleDrivenStage = computed(() =>
	isLivestreamModule.value &&
	getStagePlaybackMode(module.value) === PLAYBACK_MODE_SCHEDULE_DRIVEN
);

const shouldUseLivestream = computed(() => {
	if (isRoomDisabled.value) return false;
	if (!props.room || !module.value) return false;
	if (isPlayingTranslationVideo.value && activeTranslationVideoId.value) return false;
	if (isScheduleDrivenStage.value) {
		return props.room?.currentStream?.stream_type === STREAM_TYPE_HLS;
	}

	return module.value.type === 'livestream.native';
});

const scheduleAwaitingStream = computed(() => (
	isScheduleDrivenStage.value && props.room?.currentStream === undefined
));

// When stream schedules are enabled, the backend returns 404 (mapped to null) if
// no stream is currently active. For iframe-based streams we show a full-size
// offline placeholder (same frame size as the player) instead of showing nothing.
//
// Important: If the module has a configured default URL/ytid, we still render it
// even when there is no active schedule.
const iframeOffline = computed(() => {
	if (!props.room || !module.value) return false;
	if (shouldUseLivestream.value) return false;
	if (isPlayingTranslationVideo.value && activeTranslationVideoId.value) return false;

	const isScheduleDriven = isScheduleDrivenStage.value;
	const currentStream = isScheduleDriven ? props.room?.currentStream : null;
	const streamType = currentStream?.stream_type;
	const moduleType = module.value.type;
	if (isScheduleDriven && !currentStream?.url) return true;
	const isYouTube = isScheduleDriven ? streamType === STREAM_TYPE_YOUTUBE : moduleType === 'livestream.youtube';
	const isVimeo = isScheduleDriven ? streamType === STREAM_TYPE_VIMEO : moduleType === 'livestream.vimeo';

	if (!isYouTube && !isVimeo) return false;

	const scheduleUrl = currentStream?.url || null;

	if (isYouTube) {
		if (scheduleUrl && normalizeYoutubeVideoId(scheduleUrl)) return false;
		if (isScheduleDriven) return true;
		const ytid = module.value.config?.ytid || null;
		if (ytid && normalizeYoutubeVideoId(ytid)) return false;
		return true;
	}

	if (isVimeo) {
		if (scheduleUrl && parseVimeoUrl(scheduleUrl)) return false;
		if (isScheduleDriven) return true;
		const vimeoUrl = module.value.config?.url || null;
		if (vimeoUrl && parseVimeoUrl(vimeoUrl)) return false;
		return true;
	}

	return false;
});

const inRoomManager = computed(() => route.name === 'room:manage');
const embedInStage = ref(false);
const mediaRoot = ref(null);
const stageTeleportTarget = ref(null);

function stageHostElement() {
	return document.getElementById('room-manage-player');
}

let stageSizeObserver = null;
let stageHostObserver = null;

function stopWatchingStageHost() {
	stageHostObserver?.disconnect();
	stageHostObserver = null;
}

function watchForStageHost(path) {
	stopWatchingStageHost();
	if (typeof MutationObserver === 'undefined') return;
	stageHostObserver = new MutationObserver(() => {
		if (props.background || route.name !== 'room:manage') {
			stopWatchingStageHost();
			return;
		}
		// A newer call already replaced this observer. Do not disconnect that one.
		if (route.fullPath !== path) return;
		if (!stageHostElement()) return;
		stopWatchingStageHost();
		syncStageEmbed();
	});
	stageHostObserver.observe(document.body, { childList: true, subtree: true });
}

function placeStageIframe() {
	const iframe = iframeEl.value;
	if (!iframe) return;
	const inStage = route.name === 'room:manage' && !props.background;
	const host = inStage ? stageHostElement() : document.getElementById('media-source-iframes');
	if (!host) return;
	if (iframe.parentElement !== host) host.appendChild(iframe);
	const embedded = Boolean(inStage && host.id === 'room-manage-player');
	iframe.classList.toggle('in-stage', embedded);
	if (embedded) {
		const width = host.clientWidth;
		const height = host.clientHeight;
		iframe.removeAttribute('width');
		iframe.removeAttribute('height');
		iframe.style.position = 'absolute';
		iframe.style.top = '0';
		iframe.style.right = 'auto';
		iframe.style.bottom = 'auto';
		iframe.style.left = '0';
		iframe.style.margin = '0';
		iframe.style.border = 'none';
		iframe.style.width = width ? `${width}px` : '100%';
		iframe.style.height = height ? `${height}px` : '100%';
		if (typeof ResizeObserver !== 'undefined') {
			if (!stageSizeObserver) {
				stageSizeObserver = new ResizeObserver(() => placeStageIframe());
			}
			stageSizeObserver.observe(host);
		}
	} else {
		stageSizeObserver?.disconnect();
		iframe.style.position = '';
		iframe.style.top = '';
		iframe.style.right = '';
		iframe.style.bottom = '';
		iframe.style.left = '';
		iframe.style.margin = '';
		iframe.style.width = '';
		iframe.style.height = '';
	}
}

async function syncStageEmbed() {
	const path = route.fullPath;
	const wantsStage = route.name === 'room:manage' && !props.background;
	if (!wantsStage) {
		embedInStage.value = false;
		stageTeleportTarget.value = null;
		stopWatchingStageHost();
		placeStageIframe();
		return;
	}
	const host = stageHostElement();
	if (!host) {
		embedInStage.value = false;
		stageTeleportTarget.value = null;
		placeStageIframe();
		watchForStageHost(path);
		return;
	}
	stopWatchingStageHost();
	const root = mediaRoot.value;
	if (stageTeleportTarget.value !== host || (root && !host.contains(root))) {
		stageTeleportTarget.value = null;
		embedInStage.value = false;
		await nextTick();
		if (route.fullPath !== path || props.background || route.name !== 'room:manage') return;
		stageTeleportTarget.value = stageHostElement();
	}
	embedInStage.value = Boolean(stageTeleportTarget.value);
	await nextTick();
	if (route.fullPath !== path) return;
	placeStageIframe();
}

watch(() => [route.fullPath, props.background], () => {
	syncStageEmbed();
}, { immediate: true });

const backgroundRoomLink = computed(() => {
	if (!props.room) return props.call ? { name: 'channel', params: { channelId: props.call.channel } } : { name: 'about' };
	return { name: 'room', params: { roomId: props.room.id } };
});

watch(
	() => props.background,
	(value) => {
		if (value && consentBlockedUrl.value && !iframeEl.value) {
			emit('close')
			return
		}
		if (!iframeEl.value) return;
		if (value) {
			iframeEl.value.classList.add('background');
			iframeEl.value.classList.add('size-tiny');
		} else {
			iframeEl.value.classList.remove('background');
			iframeEl.value.classList.remove('size-tiny');
		}
	}
);

watch(
	() => [
		module.value?.type,
		module.value?.config?.prefer_server,
		module.value?.config?.server,
		module.value?.config?.mesh_url,
		module.value?.config?.url,
		module.value?.config?.ytid,
	],
	async (newVal, oldVal) => {
		if (isEqual(newVal, oldVal)) return;
		resetMainPlayerPaused();
		destroyIframe();
		iframeError.value = null;
		if (shouldUseLivestream.value) return;
		// A short pause ensures the browser network stack flushes active XMPP WebSockets
		await new Promise((r) => setTimeout(r, 150));
		await initializeIframe(false);
		await applyInterpretation(activeInterpretation.value);
	},
	{ deep: true }
);

watch(shouldUseLivestream, async (shouldUse, oldShouldUse) => {
	if (shouldUse === oldShouldUse) return;
	resetMainPlayerPaused();
	if (shouldUse) {
		destroyIframe();
	} else {
		await initializeIframe(false);
		await applyInterpretation(activeInterpretation.value);
	}
});

watch(
	() => props.room?.currentStream,
	async (newStream, oldStream) => {
		if (!isEqual(newStream, oldStream) && module.value) {
			resetMainPlayerPaused();
			if (shouldUseLivestream.value) {
				return;
			}
			destroyIframe();
			await initializeIframe(false);
			await applyInterpretation(activeInterpretation.value);
		}
	},
	{ deep: true }
);

watch(
	() => store.state.unblockedIframeDomains,
	() => {
		if (iframeEl.value) return
		if (!consentBlockedUrl.value) return // gate not active; nothing to reconcile
		const domain = getUrlDomain(consentBlockedUrl.value)
		if (domain && !isDomainBlocked(domain)) {
			consentBlockedUrl.value = null
			// Covers store-only unblocks (e.g. consent changed elsewhere) while the
			// gate URL is still set. Persistent "Remember" relies on this path only;
			// onConsentGiven skips initializeIframe for that case to avoid a double init race.
			initializeIframe(false)
		}
	}
)

let interpretationUpdateToken = 0;

watch(activeInterpretation, applyInterpretation);

async function applyInterpretation(interpConfig) {
	if (!props.room) return;
	const streamType = isScheduleDrivenStage.value ? props.room?.currentStream?.stream_type : null;
	const isYouTube = streamType === STREAM_TYPE_YOUTUBE || module.value?.type === 'livestream.youtube';

	const updateToken = ++interpretationUpdateToken;
	disconnectWhepTranslation();

	const audioSource = interpConfig?.url || interpConfig?.youtube_id || null;
	const requestedUseVideo = interpConfig?.useVideo || false;
	const translationVideoId = audioSource ? normalizeYoutubeVideoId(audioSource) : null;
	const useVideo = requestedUseVideo && !!translationVideoId;

	if (useVideo) {
		if (isPlayingTranslationVideo.value && iframeEl.value && activeTranslationVideoId.value === translationVideoId) return;
		isPlayingTranslationVideo.value = true;
		activeTranslationVideoId.value = translationVideoId;
		languageIframeUrl.value = null; // Clear any audio iframe
		destroyIframe();
		await initializeIframe(false);
		return;
	} else if (isPlayingTranslationVideo.value) {
		isPlayingTranslationVideo.value = false;
		activeTranslationVideoId.value = null;
		destroyIframe();
		await initializeIframe(false);
		if (updateToken !== interpretationUpdateToken) return;
	}

	if (audioSource) {
		if (isWhepSource(audioSource)) {
			languageIframeUrl.value = null;
			playWhepInterpretation(audioSource);
		} else {
			// Create hidden interpretation audio iframe for YouTube audio translation
			languageIframeUrl.value = getLanguageIframeUrl(audioSource);
			takeOriginalSound();
		}

		if (mainPlayerPaused.value) {
			setTimeout(() => {
				if (updateToken !== interpretationUpdateToken || !mainPlayerPaused.value) return;
				pauseTranslationAudio();
			}, 600);
		}
	} else {
		languageIframeUrl.value = null;
		setTimeout(() => {
			if (updateToken !== interpretationUpdateToken) return;
			restoreOriginalSound();
		}, 100);
	}
}

// The original sound plays until the interpreter is heard, and again whenever the interpreter goes off air.
function playWhepInterpretation(url) {
	disconnectWhepTranslation();
	const roomId = interpretationRoomId = props.room.id;
	interpretationAudio = new InterpretationAudio(url, whepAudioEl.value, {
		onWaiting: () => {
			store.commit('setInterpretationWaiting', { roomId, waiting: true });
			restoreOriginalSound();
		},
		onPlaying: () => {
			store.commit('setInterpretationWaiting', { roomId, waiting: false });
			takeOriginalSound();
			applyInterpretationVolume(interpretationVolume.value);
			if (mainPlayerPaused.value) {
				pauseTranslationAudio();
			} else {
				// Autoplay often fails for async srcObject assignments. Force play.
				resumeTranslationAudio();
			}
		},
	});
	// The stream can start playing before the interpreter is heard.
	applyInterpretationVolume(interpretationVolume.value);
	interpretationAudio.start();
}

function isWhepSource(source) {
	try {
		new URL(source);
	} catch {
		return false;
	}
	return !normalizeYoutubeVideoId(source);
}

// A YouTube audio interpretation replaces the original at once, a WHEP interpreter only while heard.
function interpretationMutesOriginal() {
	if (!hasAudioOnlyInterpretation()) return false;
	return !isWhepSource(activeInterpretation.value.url) || Boolean(interpretationAudio?.isPlaying);
}

function takeOriginalSound() {
	if (originalWasMuted === null) originalWasMuted = isOriginalMuted();
	muteMainPlayer();
}

// Give the original back as the attendee left it.
function restoreOriginalSound() {
	if (originalWasMuted === null) return;
	const wasMuted = originalWasMuted;
	originalWasMuted = null;
	if (wasMuted) return;
	youtubeReportedMuted = false;
	unmuteMainPlayer();
}

function isOriginalMuted() {
	if (!iframeEl.value) {
		const videoEl = livestream.value?.$refs?.video || livestream.value?.$el?.querySelector?.('video');
		return Boolean(videoEl?.muted);
	}
	const streamType = isScheduleDrivenStage.value ? props.room?.currentStream?.stream_type : null;
	if (streamType === STREAM_TYPE_YOUTUBE || module.value?.type === 'livestream.youtube') {
		return youtubeReportedMuted ?? Boolean(getYoutubeConfig().startMuted);
	}
	if (streamType === STREAM_TYPE_VIMEO || module.value?.type === 'livestream.vimeo') {
		// The Vimeo player does not report its mute state here, so assume the start setting.
		return Boolean(getVimeoConfig().startMuted);
	}
	return false;
}

onMounted(async () => {
	syncStageEmbed();
	window.addEventListener('message', onWindowMessage);
	if (!props.room) return;
	resetMainPlayerPaused();
	if (shouldUseLivestream.value) return;
	await initializeIframe(false);
	await applyInterpretation(activeInterpretation.value);
});

onBeforeUnmount(() => {
	isUnmounted.value = true;
	stopWatchingStageHost();
	stageSizeObserver?.disconnect();
	stageSizeObserver = null;
	window.removeEventListener('message', onWindowMessage);
	disconnectWhepTranslation();
	iframeEl.value?.remove();
	if (api.socketState !== 'open') return;
	// TODO move to store?
	if (props.room) api.call('room.leave', { room: props.room.id });
});

function hasAudioOnlyInterpretation() {
	return Boolean(activeInterpretation.value?.url && !activeInterpretation.value?.useVideo);
}

function muteMainPlayer() {
	muteYouTubePlayer();
	muteVimeoPlayer();
	const videoEl = livestream.value?.$refs?.video || livestream.value?.$el?.querySelector?.('video');
	if (videoEl) {
		videoEl.muted = true;
	}
}

function unmuteMainPlayer() {
	unmuteYouTubePlayer();
	unmuteVimeoPlayer();
	const videoEl = livestream.value?.$refs?.video || livestream.value?.$el?.querySelector?.('video');
	if (videoEl) {
		videoEl.muted = false;
	}
}

function muteVimeoPlayer() {
	if (!iframeEl.value || !iframeEl.value.contentWindow) return;
	try {
		subscribeToVimeoPlayerEvents();
		iframeEl.value.contentWindow.postMessage(
			JSON.stringify({ method: 'setMuted', value: true }),
			'*'
		);
		iframeEl.value.contentWindow.postMessage(
			JSON.stringify({ method: 'setVolume', value: 0 }),
			'*'
		);
	} catch (error) {
		console.warn('Failed to mute embedded Vimeo player', {
			roomId: props.room?.id,
			error,
		});
	}
}

function unmuteVimeoPlayer() {
	if (!iframeEl.value || !iframeEl.value.contentWindow) return;
	try {
		subscribeToVimeoPlayerEvents();
		iframeEl.value.contentWindow.postMessage(
			JSON.stringify({ method: 'setMuted', value: false }),
			'*'
		);
		iframeEl.value.contentWindow.postMessage(
			JSON.stringify({ method: 'setVolume', value: 1 }),
			'*'
		);
	} catch (error) {
		console.warn('Failed to unmute embedded Vimeo player', {
			roomId: props.room?.id,
			error,
		});
	}
}

function subscribeToVimeoPlayerEvents() {
	if (!iframeEl.value?.contentWindow) return;
	try {
		iframeEl.value.contentWindow.postMessage(
			JSON.stringify({ method: 'addEventListener', value: 'play' }),
			'*'
		);
		iframeEl.value.contentWindow.postMessage(
			JSON.stringify({ method: 'addEventListener', value: 'pause' }),
			'*'
		);
		iframeEl.value.contentWindow.postMessage(
			JSON.stringify({ method: 'addEventListener', value: 'ended' }),
			'*'
		);
	} catch (error) {
		console.warn('Failed to subscribe to embedded Vimeo player events', {
			roomId: props.room?.id,
			error,
		});
	}
}

const showVimeoPlayControl = computed(() => {
	if (!iframeEl.value || props.background || shouldUseLivestream.value) return false;
	if (isPlayingTranslationVideo.value && activeTranslationVideoId.value) return false;
	const streamType = isScheduleDrivenStage.value ? props.room?.currentStream?.stream_type : null;
	const isVimeo = streamType === STREAM_TYPE_VIMEO || module.value?.type === 'livestream.vimeo';
	if (!isVimeo) return false;
	const config = getVimeoConfig();
	return Boolean(config.hideControls && mainPlayerPaused.value);
});

function playVimeoPlayer() {
	if (!iframeEl.value?.contentWindow) return;
	try {
		subscribeToVimeoPlayerEvents();
		iframeEl.value.contentWindow.postMessage(
			JSON.stringify({ method: 'play' }),
			'*'
		);
	} catch (error) {
		console.warn('Failed to start Vimeo playback:', error);
	}
}

function getVimeoConfig() {
	const streamType = isScheduleDrivenStage.value ? props.room?.currentStream?.stream_type : null;
	const currentStream = streamType === STREAM_TYPE_VIMEO ? props.room?.currentStream : null;
	const moduleConfig = module.value?.config || {};
	const streamConfig = currentStream?.config || {};
	const raw = currentStream ? { ...moduleConfig, ...streamConfig } : moduleConfig;
	return {
		...raw,
		autoStart: shouldAutoStartStream(moduleConfig, currentStream),
	};
}

function muteYouTubePlayer() {
	if (!iframeEl.value || !iframeEl.value.contentWindow) return;
	try {
		subscribeToYouTubePlayerEvents();
		iframeEl.value.contentWindow.postMessage(
			'{"event":"command","func":"mute","args":""}',
			'*'
		);
	} catch (error) {
		console.warn('Failed to mute embedded YouTube player', {
			roomId: props.room?.id,
			error,
		});
	}
}

function youtubePlaybackConfig(config = {}) {
	return {
		autoStart: config.autoStart !== false,
		startMuted: Boolean(config.startMuted),
		enablePrivacyEnhancedMode: Boolean(config.enablePrivacyEnhancedMode),
		loop: Boolean(config.loop),
		modestBranding: Boolean(config.modestBranding),
		hideControls: Boolean(config.hideControls),
		noRelated: Boolean(config.noRelated),
		disableKb: Boolean(config.disableKb),
		showInfo: Boolean(config.showInfo),
	};
}

function getYoutubeConfig() {
	const streamType = isScheduleDrivenStage.value ? props.room?.currentStream?.stream_type : null;
	const currentStream = streamType === STREAM_TYPE_YOUTUBE ? props.room?.currentStream : null;
	const moduleConfig = module.value?.config || {};
	const streamConfig = currentStream?.config || {};
	const raw = currentStream ? { ...moduleConfig, ...streamConfig } : moduleConfig;
	return youtubePlaybackConfig({
		...raw,
		autoStart: shouldAutoStartStream(moduleConfig, currentStream),
	});
}

function getYoutubeEmbedUrl(videoIdOrUrl, options = {}) {
	const ytid = normalizeYoutubeVideoId(videoIdOrUrl) || videoIdOrUrl;
	if (!ytid) return null;
	const params = new URLSearchParams();
	params.set('autoplay', options.autoplay ? '1' : '0');
	params.set('mute', options.startMuted ? '1' : '0');
	params.set('playsinline', '1');
	params.set('enablejsapi', '1');
	const origin = options.origin || window.location.origin;
	if (origin) params.set('origin', origin);
	params.set('cc_load_policy', '0');
	if (options.hideControls) params.set('controls', '0');
	if (options.noRelated) params.set('rel', '0');
	if (options.showInfo) {
		params.set('showinfo', '0');
		params.set('iv_load_policy', '3');
	}
	if (options.disableKb) params.set('disablekb', '1');
	if (options.loop) {
		params.set('loop', '1');
		params.set('playlist', ytid);
	}
	if (options.modestBranding) params.set('modestbranding', '1');
	const domain = options.enablePrivacyEnhancedMode
		? 'www.youtube-nocookie.com'
		: 'www.youtube.com';
	return `https://${domain}/embed/${ytid}?${params}`;
}

function disconnectWhepTranslation() {
	if (!interpretationAudio) return;
	interpretationAudio.stop();
	interpretationAudio = null;
	store.commit('setInterpretationWaiting', { roomId: interpretationRoomId, waiting: false });
}

function unmuteYouTubePlayer() {
	if (!iframeEl.value || !iframeEl.value.contentWindow) return;
	try {
		subscribeToYouTubePlayerEvents();
		iframeEl.value.contentWindow.postMessage(
			'{"event":"command","func":"unMute","args":""}',
			'*'
		);
	} catch (error) {
		console.warn('Failed to unmute embedded YouTube player', {
			roomId: props.room?.id,
			error,
		});
	}
}

function pauseTranslationAudio() {
	if (whepAudioEl.value && !whepAudioEl.value.paused) {
		whepAudioEl.value.pause();
	}
	pauseYouTubeTranslationIframe();
}

function resumeTranslationAudio() {
	if (whepAudioEl.value && whepAudioEl.value.srcObject) {
		whepAudioEl.value.play().catch(e =>
			console.warn('Failed to resume WHEP interpretation audio:', e)
		);
	}
	resumeYouTubeTranslationIframe();
}

function pauseYouTubeTranslationIframe() {
	const iframe = translationIframeEl.value;
	if (!iframe?.contentWindow) return;
	try {
		iframe.contentWindow.postMessage(
			'{"event":"command","func":"pauseVideo","args":""}',
			'*'
		);
	} catch (error) {
		console.warn('Failed to pause translation iframe:', error);
	}
}

function resumeYouTubeTranslationIframe() {
	const iframe = translationIframeEl.value;
	if (!iframe?.contentWindow) return;
	try {
		iframe.contentWindow.postMessage(
			'{"event":"command","func":"playVideo","args":""}',
			'*'
		);
	} catch (error) {
		console.warn('Failed to resume translation iframe:', error);
	}
}

function onMainPlayerPlaybackChanged(isPlaying) {
	mainPlayerPaused.value = !isPlaying;
	if (!activeInterpretation.value?.url) return;
	if (isPlaying) {
		resumeTranslationAudio();
	} else {
		pauseTranslationAudio();
	}
}

function resetMainPlayerPaused() {
	mainPlayerPaused.value = !getEffectiveStreamAutoStart();
}

function onTranslationIframeLoaded() {
	const iframe = translationIframeEl.value;
	if (iframe?.contentWindow) {
		try {
			iframe.contentWindow.postMessage(
				JSON.stringify({ event: 'listening', id: 'translation', channel: 'widget' }),
				'*'
			);
		} catch (error) {
			console.warn('Failed to subscribe to translation iframe events:', error);
		}
	}
	if (mainPlayerPaused.value) {
		pauseYouTubeTranslationIframe();
	} else {
		resumeTranslationAudio();
	}
}

function onWindowMessage(event) {
	let data = event.data;
	if (typeof data === 'string') {
		try {
			data = JSON.parse(data);
		} catch {
			return;
		}
	}
	if (!data || typeof data !== 'object') return;

	const fromTranslation = Boolean(
		translationIframeEl.value?.contentWindow &&
		event.source === translationIframeEl.value.contentWindow
	);
	if (fromTranslation) {
		if (data.event === 'onReady' || data.event === 'initialDelivery') {
			applyInterpretationVolume(interpretationVolume.value);
		}
		return;
	}

	if (!iframeEl.value?.contentWindow || event.source !== iframeEl.value.contentWindow) return;

	if (data.event === 'eventyay:operational' && data.action === 'zoom.sdk') {
		const zoomCodes = new Set(['sdk_missing', 'join_failed', 'init_failed', 'sdk_exception']);
		logOperational({
			action: 'zoom.sdk',
			outcome: data.outcome === 'success' ? 'success' : 'failure',
			backend: 'zoom',
			error_code: zoomCodes.has(data.error_code) ? data.error_code : 'sdk_exception',
		});
		return;
	}

	if (
		data.event === 'zoom:leave' ||
		data.action === 'leave' ||
		data.event === 'hangup' ||
		data.type === 'hangup' ||
		data.event === 'loungemesh:leave' ||
		data.action === 'loungemesh:leave' ||
		(data.source === 'loungemesh' && (data.action === 'leave' || data.type === 'hangup' || data.event === 'hangup' || data.type === 'leave'))
	) {
		emit('leave', props.room);
		destroyIframe();
		if (route.name === 'room' || route.name === 'room:manage' || route.params?.roomId) {
			router.push({ name: 'about' }).catch(() => {
				router.push('/').catch(() => {});
			});
		}
		return;
	}

	// Vimeo player events
	if (data.event === 'ready') {
		subscribeToVimeoPlayerEvents();
		return;
	}
	if (data.event === 'play') {
		onMainPlayerPlaybackChanged(true);
		return;
	}
	if (data.event === 'pause' || data.event === 'ended') {
		onMainPlayerPlaybackChanged(false);
		return;
	}

	if (data.event === 'infoDelivery' && typeof data.info?.muted === 'boolean' && originalWasMuted === null) {
		youtubeReportedMuted = data.info.muted;
	}

	let playerState = null;
	if (data.event === 'onStateChange' && typeof data.info === 'number') {
		playerState = data.info;
	} else if (data.event === 'infoDelivery' && typeof data.info?.playerState === 'number') {
		playerState = data.info.playerState;
	}
	if (playerState === null) return;

	if (playerState === 1) {
		onMainPlayerPlaybackChanged(true);
	} else if (playerState === 2 || playerState === 0) {
		onMainPlayerPlaybackChanged(false);
	}
}

function subscribeToYouTubePlayerEvents() {
	if (!iframeEl.value?.contentWindow) return;
	try {
		iframeEl.value.contentWindow.postMessage(
			JSON.stringify({ event: 'listening', id: iframeEl.value.id }),
			'*'
		);
		iframeEl.value.contentWindow.postMessage(
			JSON.stringify({ event: 'command', func: 'addEventListener', args: ['onStateChange'] }),
			'*'
		);
	} catch (error) {
		console.warn('Failed to subscribe to embedded YouTube player events', {
			roomId: props.room?.id,
			error,
		});
	}
}

async function initializeIframe(mute, skipConsentCheck = false) {
	if (!module.value) return;
	if (isRoomDisabled.value) return;
	if (shouldUseLivestream.value) return;
	if (isVideoCall.value) return;
	if (iframeOffline.value) return;
	if (iframeEl.value) return; // already initialised
	if (iframeInitInProgress) return;
	iframeInitInProgress = true;
	iframeError.value = null;
	let backend = 'iframe';
	try {
		let iframeUrl;
		let hideIfBackground = false;
		let isYouTube = false;
		let isVimeo = false;
		let jitsiConfig = null;
		const isScheduleDriven = isScheduleDrivenStage.value;
		const currentStream = isScheduleDriven ? props.room?.currentStream : null;
		const streamType = currentStream?.stream_type;
		const activeInterpVideoId = activeInterpretation.value?.useVideo && (activeInterpretation.value?.url || activeInterpretation.value?.youtube_id)
			? normalizeYoutubeVideoId(activeInterpretation.value.url || activeInterpretation.value.youtube_id)
			: null;
		const effectiveModuleType = activeInterpVideoId
			? 'livestream.youtube'
			: streamType === STREAM_TYPE_YOUTUBE
			? 'livestream.youtube'
			: streamType === STREAM_TYPE_VIMEO
			? 'livestream.vimeo'
			: (!isScheduleDriven ? module.value.type : null);

		switch (effectiveModuleType) {
			case 'call.zoom': {
				backend = 'zoom';
				({ url: iframeUrl } = await api.call('zoom.room_url', {
					room: props.room.id,
				}));
				hideIfBackground = true;
				break;
			}
			case 'call.loungemesh': {
				backend = 'loungemesh';
				({ url: iframeUrl } = await api.call('loungemesh.room_url', {
					room: props.room.id,
				}));
				hideIfBackground = true;
				break;
			}
			case 'livestream.vimeo': {
				isVimeo = true;
				let vimeoUrl = null;
				if (streamType === STREAM_TYPE_VIMEO && currentStream?.url) {
					vimeoUrl = currentStream.url;
				} else if (!isScheduleDriven && module.value.type === 'livestream.vimeo' && module.value.config?.url) {
					vimeoUrl = module.value.config.url;
				}
				if (!vimeoUrl || !parseVimeoUrl(vimeoUrl)) {
					iframeError.value = new Error('Invalid Vimeo URL');
					break;
				}
				const config = getVimeoConfig();
				const isMutedForInterpretation = interpretationMutesOriginal();
				originalWasMuted = isMutedForInterpretation ? Boolean(mute || config.startMuted) : null;
				const shouldStartMuted = Boolean(
					mute || config.startMuted || isMutedForInterpretation
				);
				const shouldAutoplay = config.autoStart !== false;
				iframeUrl = getVimeoEmbedUrl(vimeoUrl, {
					autoplay: shouldAutoplay,
					startMuted: shouldStartMuted,
					loop: Boolean(config.loop),
					hideControls: Boolean(config.hideControls),
					disableKb: Boolean(config.disableKb),
					dnt: Boolean(config.dnt || config.enablePrivacyEnhancedMode),
					showInfo: Boolean(config.showInfo),
					password: config.password || '',
				});
				break;
			}
			case 'livestream.youtube': {
				isYouTube = true;
				let ytid;
				const translationVideoId = activeInterpVideoId;
				if (translationVideoId) {
					ytid = translationVideoId;
					isPlayingTranslationVideo.value = true;
					activeTranslationVideoId.value = translationVideoId;
				} else if (streamType === STREAM_TYPE_YOUTUBE && currentStream?.url) {
					ytid = normalizeYoutubeVideoId(currentStream.url);
					isPlayingTranslationVideo.value = false;
					activeTranslationVideoId.value = null;
				} else if (!isScheduleDriven && module.value.type === 'livestream.youtube' && module.value.config?.ytid) {
					ytid = normalizeYoutubeVideoId(module.value.config.ytid);
					isPlayingTranslationVideo.value = false;
					activeTranslationVideoId.value = null;
				} else {
					ytid = null;
					isPlayingTranslationVideo.value = false;
					activeTranslationVideoId.value = null;
				}
				if (!ytid) {
					iframeError.value = new Error('Invalid YouTube video ID');
					break;
				}
				const config = getYoutubeConfig();
				const isMutedForInterpretation = interpretationMutesOriginal();
				originalWasMuted = isMutedForInterpretation ? Boolean(mute || config.startMuted) : null;
				youtubeReportedMuted = null;
				const shouldStartMuted = Boolean(
					mute || config.startMuted || isMutedForInterpretation
				);
				const shouldAutoplay = Boolean(config.autoStart !== false && !config.hideControls);
				iframeUrl = getYoutubeEmbedUrl(ytid, {
					autoplay: shouldAutoplay,
					startMuted: shouldStartMuted,
					hideControls: config.hideControls,
					noRelated: config.noRelated,
					showInfo: config.showInfo,
					disableKb: config.disableKb,
					loop: config.loop,
					modestBranding: config.modestBranding,
					enablePrivacyEnhancedMode: config.enablePrivacyEnhancedMode,
					origin: window.location.origin,
				});
				break;
			}
		}
		if (!iframeUrl || isUnmounted.value) return;

		// Check iframe consent policy before creating the element.
		// skipConsentCheck is set when the user clicked "Show" in the consent gate
		// so the iframe can be created even for the "Show once" (non-persistent) path.
		// Consent applies to all iframe providers (including BBB/Zoom). hideIfBackground
		// only affects CSS for miniplayer layout, not whether consent is required.
		if (!skipConsentCheck) {
			const urlDomain = getUrlDomain(iframeUrl)
			if (isDomainBlocked(urlDomain)) {
				consentBlockedUrl.value = iframeUrl
				return
			}
		}
		// Consent is satisfied (or not required); clear any previous gate.
		consentBlockedUrl.value = null

		const iframe = document.createElement('iframe');
		iframe.src = iframeUrl;
		iframe.classList.add('iframe-media-source');
		iframe.setAttribute('frameborder', '0');
		iframe.style.border = 'none';
		if (hideIfBackground) {
			iframe.classList.add('hide-if-background');
		}
		// Add background and size-tiny classes if in background mode
		if (props.background) {
			iframe.classList.add('background');
			iframe.classList.add('size-tiny');
		}
		// Set iframe permissions and attributes
		iframe.allow =
			'screen-wake-lock *; camera *; microphone *; fullscreen *; display-capture *; encrypted-media *; clipboard-write *; clipboard-read *; autoplay *';
		iframe.allowFullscreen = true;
		iframe.setAttribute('allowusermedia', 'true');
		iframe.setAttribute('allowfullscreen', ''); // iframe.allowfullscreen is not enough in firefox
		// Set referrerpolicy for YouTube embed compatibility (fixes Error 153)
		// https://developers.google.com/youtube/terms/required-minimum-functionality#embedded-player-api-client-identity
		if (isYouTube) {
			iframe.setAttribute('referrerpolicy', 'strict-origin-when-cross-origin');
			iframe.id = `youtube-player-${Date.now()}`;
		} else if (isVimeo) {
			iframe.id = `vimeo-player-${Date.now()}`;
		}
		const container = document.querySelector('#media-source-iframes');
		if (!container) return;
		container.appendChild(iframe);
		iframeEl.value = iframe;
		placeStageIframe();

		// Wait for iframe to load before sending postMessage commands
		if (isYouTube) {
			iframe.onload = () => {
				placeStageIframe();
				subscribeToYouTubePlayerEvents();
				if (getYoutubeConfig().startMuted || mute || originalWasMuted !== null) {
					muteYouTubePlayer();
				}
			};
		} else if (isVimeo) {
			iframe.onload = () => {
				placeStageIframe();
				subscribeToVimeoPlayerEvents();
			};
		}
	} catch (error) {
		iframeError.value = error;
		logOperational({
			action: backend === 'zoom' ? 'zoom.sdk' : 'iframe.error',
			outcome: 'failure',
			backend,
			error_code: 'room_url_failed',
		});
	} finally {
		iframeInitInProgress = false;
	}
}

function destroyIframe() {
	if (iframeEl.value) {
		try {
			if (iframeEl.value.contentWindow) {
				iframeEl.value.contentWindow.postMessage(
					{ type: 'loungemesh:leave', action: 'leave', source: 'eventyay' },
					'*'
				);
			}
			// Unload document to immediately terminate all active WebSockets/WebRTC
			iframeEl.value.src = 'about:blank';
		} catch (_) {}
		iframeEl.value.remove();
		iframeEl.value = null;
	}
	languageIframeUrl.value = null;
	disconnectWhepTranslation();
	consentBlockedUrl.value = null;
	iframeInitInProgress = false;
}



function onConsentGiven(persistent) {
	if (persistent) {
		// Store commit runs first; unblockedIframeDomains watcher clears the gate and
		// calls initializeIframe once. Calling it here too can race with overlapping async inits.
		return
	}
	consentBlockedUrl.value = null
	initializeIframe(false, true)
}

function retryIframe() {
	iframeError.value = null
	initializeIframe(false, false)
}

function isPlaying() {
	if (props.call) {
		return janus.value?.roomId;
	}
	if (shouldUseLivestream.value) {
		return livestream.value?.playing && !livestream.value?.offline;
	}
	if (isVideoCall.value) {
		return true;
	}
	if (module.value?.type === 'call.janus') {
		return janus.value?.roomId;
	}
	// For every iframe-based module (BBB, Zoom, YouTube, Vimeo, custom iframe):
	// the room is "playing" only when the iframe element actually exists.
	// This correctly returns false when consent is pending (no iframe yet),
	// preventing App.vue from activating the miniplayer.
	return !!iframeEl.value;
}

function getLanguageIframeUrl(languageUrl) {
	if (!languageUrl) return null;
	const config = getYoutubeConfig();
	const videoId = normalizeYoutubeVideoId(languageUrl) || languageUrl;
	const activeStreamConfig = props.room?.currentStream?.config || module.value?.config || {};
	const shouldAutoplay = activeStreamConfig.autoStart !== false && config.autoStart !== false;
	return getYoutubeEmbedUrl(videoId, {
		autoplay: shouldAutoplay,
		startMuted: Boolean(config.startMuted),
		hideControls: true,
		noRelated: config.noRelated,
		showInfo: config.showInfo,
		disableKb: config.disableKb,
		loop: config.loop,
		modestBranding: config.modestBranding,
		enablePrivacyEnhancedMode: config.enablePrivacyEnhancedMode,
		origin: window.location.origin,
	});
}

// Expose instance methods (used by parents via template refs)
defineExpose({ isPlaying });
</script>
<style lang="stylus">
.c-media-source
	position: absolute
	width: 0
	height: 0
	&.is-embedded
		z-index: 2
		pointer-events: none
		.c-livestream:not(.size-tiny),
		.c-video-call-frame,
		.vimeo-chromeless-play-control,
		.iframe-error,
		.iframe-consent-gate,
		.player-load-error,
		.bunt-button,
		button
			pointer-events: auto
		.vimeo-chromeless-play-control
			position: absolute
			top: 50%
			left: 50%
			transform: translate(-50%, -50%)
			z-index: 3
	&.in-room-manager
		.c-livestream,
		.c-video-call-frame,
		iframe.iframe-media-source,
		.iframe-error,
		.iframe-consent-gate,
		.player-load-error
			&:not(.size-tiny):not(.background)
				border-radius: 0
		&:not(.is-embedded):not(.in-background)
			.c-livestream,
			.c-video-call-frame,
			.iframe-error,
			.iframe-consent-gate,
			.player-load-error
				&:not(.size-tiny):not(.background)
					opacity: 0
					pointer-events: none
	&.in-background
		z-index: 101
	.background-room
		position: fixed
		top: 51px
		right: 4px
		card()
		display: flex
		align-items: center
		height: 48px
		min-width: 280px
		max-width: 380px
		.description
			flex: auto
			align-self: stretch
			padding: 4px 8px
			max-width: 238px
			.hint
				color: $clr-secondary-text-light
				font-size: 10px
				margin-bottom: 2px
			.room-name
				color: var(--clr-text-primary)
				font-weight: 500
				flex-grow: 0
				ellipsis()
		.global-placeholder
			width: 86px
			flex: none
		.bunt-icon-button
			icon-button-style(style: clear)
			margin: 0 2px
		+below('l')
			top: 51px
	.background-room-enter-active, .background-room-leave-active
		transition: transform .3s ease
	// .background-room-enter-active
	// 	transition-delay: .1s
	.background-room-enter-from, .background-room-leave-to
		transform: translate(calc(-1 * var(--chatbar-width)), 52px)
.c-media-source .c-livestream, .c-media-source .iframe-error, iframe.iframe-media-source
	position: fixed
	border: none
	outline: none
	&.size-tiny, &.background
		transition: all .3s ease
		bottom: calc(var(--vh100) - 48px - 51px)
		right: 4px + 36px + 4px
		+below('l')
			bottom: calc(var(--vh100) - 48px - 48px - 3px)
	&:not(.size-tiny):not(.background)
		top: var(--mediasource-placeholder-top, 104px)
		left: var(--mediasource-placeholder-left, var(--sidebar-width))
		width: var(--mediasource-placeholder-width, 100vw)
		height: var(--mediasource-placeholder-height, var(--mobile-media-height, 40vh))
		border-radius: 0
		overflow: hidden
		+below('m')
			left: var(--mediasource-placeholder-left, 0px)
			border-radius: 0

.c-media-source .c-video-call-frame
	position: fixed
	transition: all .25s ease
	&:not(.size-tiny):not(.background)
		top: var(--mediasource-placeholder-top, 104px)
		left: var(--mediasource-placeholder-left, var(--sidebar-width))
		width: var(--mediasource-placeholder-width, 100vw)
		height: var(--mediasource-placeholder-height, var(--mobile-media-height, 40vh))
		border-radius: 0
		overflow: hidden
	&.size-tiny, &.background
		top: auto
		left: auto
		bottom: 24px
		right: 24px
		width: 380px
		height: 240px
		border-radius: 12px
		box-shadow: 0 16px 36px rgba(0, 0, 0, 0.22)
		border: 1px solid #e2e8f0
		z-index: 200
		overflow: hidden
		background-color: #ffffff
#room-manage-player > .c-media-source.is-embedded
	position: absolute
	top: 0
	right: 0
	bottom: 0
	left: 0
	width: auto
	height: auto
#room-manage-player > .c-media-source.is-embedded .c-livestream:not(.size-tiny):not(.background),
#room-manage-player > .c-media-source.is-embedded .c-video-call-frame:not(.size-tiny):not(.background),
#room-manage-player > .c-media-source.is-embedded .iframe-error:not(.size-tiny):not(.background),
#room-manage-player > .c-media-source.is-embedded .iframe-consent-gate:not(.size-tiny):not(.background),
#room-manage-player > .c-media-source.is-embedded .player-load-error:not(.size-tiny):not(.background)
	position: absolute
	top: 0
	right: 0
	bottom: 0
	left: 0
	width: auto
	height: auto
	max-height: none
	margin: 0
	transform: none
	border-radius: 0
	transition: none

iframe.iframe-media-source.in-stage:not(.size-tiny):not(.background)
	position: absolute
	top: 0
	right: auto
	bottom: auto
	left: 0
	width: 100%
	height: 100%
	max-width: none
	max-height: none
	margin: 0
	border-radius: 0
	z-index: 0
	pointer-events: auto

iframe.iframe-media-source
	border: none
	&.jitsi-media-source
		// Jitsi External API writes inline width/height on the generated iframe.
		&:not(.in-stage):not(.size-tiny):not(.background)
			top: var(--mediasource-placeholder-top, 104px) !important
			left: var(--mediasource-placeholder-left, var(--sidebar-width)) !important
			width: var(--mediasource-placeholder-width, 100vw) !important
			height: var(--mediasource-placeholder-height, var(--mobile-media-height, 40vh)) !important
	&.background
		pointer-events: none
		height: 48px !important
		width: 86px !important
		z-index: 101
		&.hide-if-background
			width: 0 !important
			height: 0 !important
.c-media-source .iframe-consent-gate
	position: fixed
	display: flex
	transition: all .3s ease
	z-index: 1
	top: var(--mediasource-placeholder-top, 104px)
	left: var(--mediasource-placeholder-left, var(--sidebar-width))
	width: var(--mediasource-placeholder-width, 100vw)
	height: var(--mediasource-placeholder-height, var(--mobile-media-height, 40vh))
	.c-iframe-blocker
		flex: auto
.c-media-source .player-load-error
	display: flex
	flex-direction: column
	align-items: center
	justify-content: center
	gap: 12px
	box-sizing: border-box
	width: var(--mediasource-placeholder-width, 100%)
	min-height: 120px
	padding: 16px
	text-align: center
	background-color: $clr-blue-grey-200
	color: $clr-secondary-text-light
	p
		margin: 0
	button
		font: inherit
		cursor: pointer
.c-media-source .iframe-error
	display: flex
	justify-content: center
	align-items: center
	background-color: #1e293b
	z-index: 1
	overflow: hidden
	// Fallbacks prevent the overlay from shrinking to its text when
	// --mediasource-placeholder-* are not yet available.
	&:not(.size-tiny):not(.background)
		width: var(--mediasource-placeholder-width, 100vw)
		height: var(--mediasource-placeholder-height, var(--mobile-media-height, 40vh))
	&.size-tiny, &.background
		width: 86px
		height: 48px
		pointer-events: none
		z-index: 101
	.offline-card, .error-card
		display: flex
		flex-direction: column
		align-items: center
		justify-content: center
		gap: 12px
		padding: 24px
		text-align: center
		color: #f8fafc
		.mdi
			font-size: 48px
			color: #ef4444
		.error-title, .offline-title
			font-size: 18px
			font-weight: 600
			margin: 0
		.error-subtitle, .offline-subtitle
			font-size: 14px
			color: #94a3b8
			max-width: 480px
			margin: 0
		.btn-retry
			background-color: #2185d0
			color: #ffffff
			border-radius: 6px
			margin-top: 8px
	&.size-tiny, &.background
		.offline-card, .error-card
			display: none
.c-media-source .vimeo-chromeless-play-control
	position: fixed
	display: flex
	align-items: center
	justify-content: center
	z-index: 100
	background: transparent
	border: none
	cursor: pointer
	padding: 0
	margin: 0
	width: 72px
	height: 72px
	border-radius: 50%
	&:not(.size-tiny):not(.background)
		top: calc(var(--mediasource-placeholder-top, 104px) + 0.5 * var(--mediasource-placeholder-height, var(--mobile-media-height, 40vh)))
		left: calc(var(--mediasource-placeholder-left, var(--sidebar-width)) + 0.5 * var(--mediasource-placeholder-width, 100vw))
		transform: translate(-50%, -50%)
	.play-icon-circle
		width: 72px
		height: 72px
		border-radius: 50%
		background: rgba(0, 0, 0, 0.7)
		color: #ffffff
		display: flex
		align-items: center
		justify-content: center
		font-size: 40px
		transition: transform 0.2s ease, background 0.2s ease
		box-shadow: 0 4px 12px rgba(0, 0, 0, 0.4)
	&:hover .play-icon-circle, &:focus-visible .play-icon-circle
		background: rgba(0, 0, 0, 0.9)
		transform: scale(1.1)
</style>
