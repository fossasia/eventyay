<template lang="pug">
.c-chat(:class="[mode]")
	template(v-if="channel")
		.main-chat
			scrollbars.timeline(y, ref="timeline", @scroll="timelineScrolled", v-resize-observer="onResize", @resize="onResize")
				infinite-scroll(v-if="syncedScroll", :loading="fetchingMessages", @load="fetchMessages")
					div
				chat-message(v-for="(message, index) of filteredTimeline", :key="message.event_id", :message="message", :previousMessage="filteredTimeline[index - 1]", :nextMessage="filteredTimeline[index + 1]", :mode="mode", @showUserCard="showUserCard")
			.warning(v-if="mergedWarning")
				.content
					ChatContent(:content="$t('This message was not visible to {{count}} people.', {count: mergedWarning.missed_users.length, missedUsers: mergedWarning.missed_users})", @clickMention="showUserCard")
				bunt-icon-button(@click="$store.dispatch('chat/dismissWarnings')") close
			.chat-input
				connection-lost-prompt(v-if="showInputConnectionLost", inline)
				.no-permission(v-if="room && room.permissions && !room.permissions.includes('room:chat.join')") {{ $t("Sorry, you can't join this channel.") }}
				bunt-button(v-else-if="!activeJoinedChannel", @click="join") {{ $t('join chat') }}
				.no-permission(v-else-if="room && room.permissions && !room.permissions.includes('room:chat.send')") {{ $t('This channel is readonly.') }}
				chat-input(v-else, @send="send")
		.user-list(v-if="mode === 'standalone' && showUserlist && $mq.above['m']")
			.user-list-info(v-if="sortedMembers.length > 2")
				span {{ $t('Channel members') }}
				.user-count
					| {{ sortedMembers.length }}
			scrollbars(y)
				.user(v-for="user of sortedMembers", @click="showUserCard($event, user)")
					avatar(:user="user", :size="28")
					span.display-name
						| {{ user.profile.display_name }}
						span.ui-badge(v-for="badge in user.badges") {{ badge }}
		chat-user-card(v-if="userCardUser", ref="avatarCard", :user="userCardUser", @close="closeUserCard")
</template>
<script setup>
import { ref, computed, watch, nextTick, onMounted, onBeforeUnmount } from 'vue'
import { useStore } from 'vuex'
import { createPopper } from '@popperjs/core'

import ChatContent from 'components/ChatContent'
import Avatar from 'components/Avatar'
import ChatInput from 'components/ChatInput'
import ChatUserCard from 'components/ChatUserCard'
import ChatMessage from './ChatMessage'
import InfiniteScroll from './InfiniteScroll'
import ConnectionLostPrompt from 'components/ConnectionLostPrompt'

// Props & Emits
const props = defineProps({
	room: Object,
	module: {
		type: Object,
		required: true
	},
	mode: {
		type: String, // 'standalone', 'compact'
		default: 'compact'
	},
	showUserlist: {
		type: Boolean,
		default: true
	},
	hiddenMessageIds: {
		type: Array,
		default: () => []
	}
})
const emit = defineEmits(['change'])

// Store
const store = useStore()

// Local state
const userCardUserId = ref(null)
const userCardFallback = ref(null)
const userCardUser = computed(() => {
	if (!userCardUserId.value) return null
	return usersLookup.value?.[userCardUserId.value] || userCardFallback.value
})
const scrollPosition = ref(0)
const syncedScroll = ref(true)

// Refs to child components
const timeline = ref(null)
const avatarCard = ref(null)

// Store-derived state
const connected = computed(() => store.state.connected)
const showInputConnectionLost = computed(() => Boolean(store.state.offlineInput?.pendingRun))
const channel = computed(() => store.state.chat.channel)
const members = computed(() => store.state.chat.members)
const usersLookup = computed(() => store.state.chat.usersLookup)
const timelineState = computed(() => store.state.chat.timeline)
const fetchingMessages = computed(() => store.state.chat.fetchingMessages)
const warnings = computed(() => store.state.chat.warnings || [])
const activeJoinedChannel = computed(() => store.getters['chat/activeJoinedChannel'])
const polls = computed(() => store.state.poll?.polls)

// Computed values
const filteredTimeline = computed(() => {
	// We want to hide join/leave event (a) in rooms with force join (b) in stage chats (c) in direct messages
	const showJoinleave = props.mode === 'standalone' && props.room && !props.room.force_join
	return (timelineState.value || []).filter(message =>
		(showJoinleave || message.event_type !== 'channel.member') &&
		message.content.type !== 'deleted' &&
		!message.replaces &&
		!props.hiddenMessageIds.includes(message.event_id) &&
		(!message.content.poll_id || polls.value?.find(poll => poll.id === message.content.poll_id))
	)
})

const sortedMembers = computed(() => {
	return [...(members.value || [])].sort((a, b) => {
		const aBadges = a.badges?.length || 0
		const bBadges = b.badges?.length || 0
		if (aBadges === bBadges) {
			return (a.profile?.display_name || '').localeCompare(b.profile?.display_name || '')
		}
		return bBadges - aBadges
	})
})

const mergedWarning = computed(() => {
	if (!warnings.value?.length) return null
	return {
		missed_users: warnings.value.flatMap(warning =>
			warning.missed_users.map(user => '@' + user.id)
		)
	}
})

// Watchers
watch(connected, (value) => {
	if (value && props.module?.channel_id) {
		// resubscribe
		store.dispatch('chat/subscribe', { channel: props.module.channel_id, config: props.module.config })
	}
})

watch(() => props.module?.channel_id, (newChannelId, oldChannelId) => {
	if (newChannelId && newChannelId !== oldChannelId) {
		if (oldChannelId) {
			store.dispatch('chat/unsubscribe')
		}
		store.dispatch('chat/subscribe', { channel: newChannelId, config: props.module?.config })
	}
})

const hasLoadedTimeline = ref(false)
watch(filteredTimeline, async () => {
	await nextTick()
	refreshScrollbar()
	syncedScroll.value = true
	if (!hasLoadedTimeline.value) {
		hasLoadedTimeline.value = true
		return
	}
	emit('change')
})

// Lifecycle
onMounted(() => {
	if (props.module?.channel_id) {
		store.dispatch('chat/subscribe', { channel: props.module.channel_id, config: props.module.config })
	}
})

onBeforeUnmount(() => {
	store.dispatch('chat/unsubscribe')
})

// Methods
function fetchMessages() {
	syncedScroll.value = false
	store.dispatch('chat/fetchMessages')
}

function timelineScrolled() {
	const scrollEl = timeline.value?.$refs?.content
	if (!scrollEl) return
	scrollPosition.value = scrollEl.scrollHeight - scrollEl.scrollTop - scrollEl.clientHeight
}

function onResize() {
	refreshScrollbar()
}

function refreshScrollbar() {
	const scrollEl = timeline.value?.$refs?.content
	if (!scrollEl || !timeline.value?.scrollTop) return
	timeline.value.scrollTop(scrollEl.scrollHeight - scrollPosition.value - scrollEl.clientHeight)
}

function join() {
	store.dispatch('chat/join')
}

function send(content) {
	store.dispatch('chat/sendMessage', { content })
}

function closeUserCard() {
	userCardUserId.value = null
	userCardFallback.value = null
}

async function showUserCard(event, user, placement = 'left-start') {
	console.log(user.id)
	userCardUserId.value = user.id
	userCardFallback.value = user
	await nextTick()
	const target = event.target.closest('.user') || event.target
	if (!avatarCard.value?.$refs?.card) return
	createPopper(target, avatarCard.value.$refs.card, {
		placement,
		strategy: 'fixed',
		modifiers: [{
			name: 'flip',
			options: {
				flipVariations: false
			},
		}, {
			name: 'preventOverflow',
			options: {
				padding: 8
			}
		}]
	})
}
</script>
<style lang="stylus">
.c-chat
	flex: auto
	background-color: $clr-white
	display: flex
	min-width: 0
	position: relative
	min-height: 0
	.main-chat
		flex: auto
		display: flex
		flex-direction: column
		min-width: 0
		min-height: 0
	.timeline
		flex: 1
	.timeline .scroll-content
		flex: auto
		display: flex
		overflow-anchor: none
		.message
			padding-top: 8px
		> :first-child
			margin-top: auto
	.warning
		display: flex
		align-items: center
		justify-content: space-between
		padding: 0 0 0 16px
		background-color: $clr-orange-100
		border-radius: 8px
		margin: 8px 14px 0 14px
		.bunt-icon-button
			icon-button-style(style: clear)
	.content .mention
		display: inline-block
		background-color: var(--clr-primary)
		color: var(--clr-input-primary-fg)
		font-weight: 500
		border-radius: 4px
		padding: 0 2px
		margin: 0 2px
		cursor: pointer
		&::before
			content: '@'
			font-family: monospace
	.chat-input
		flex: none
		min-height: 0
		padding: 10px 12px 12px
		box-sizing: border-box
		display: flex
		justify-content: stretch
		align-items: stretch
		background: var(--clr-surface, #ffffff)
		border-top: 1px solid var(--clr-grey-200, #e2e8f0)
		.no-permission
			width: 100%
			padding: 8px 4px
			font-size: 13px
			color: var(--clr-text-secondary, #64748b)
			text-align: center
		.bunt-button
			themed-button-primary()
			width: 100%
			border-radius: 4px
			height: 40px
			min-height: 40px
			padding: 0 16px
			font-size: 14px
			font-weight: 600
	&.compact
		flex-direction: column
		justify-content: stretch
		.timeline
			min-height: 0
	&.standalone
		min-height: 0
		min-width: 0
		.timeline
			grid-area: timeline
		.chat-input
			grid-area: input
		.user-list
			flex: none
			display: flex
			flex-direction: column
			width: 240px
			grid-area: sidebar
			border-left: border-separator()
			.c-scrollbars
				flex: auto
				.scroll-content
					padding: 16px 0
			.user
				flex: none
				display: flex
				align-items: center
				cursor: pointer
				padding: 2px 16px
				&:hover
					background-color: $clr-grey-100
				.display-name
					margin-left: 8px
			.user-list-info
				flex: none
				display: flex
				justify-content: space-between
				padding: 16px
				background-color: $clr-grey-100
				text-align: right
				.user-count
					font-weight: 600
					color: $clr-secondary-text-light
</style>
