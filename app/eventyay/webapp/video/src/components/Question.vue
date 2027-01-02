<template lang="pug">
.c-question(:class="{queued: question.state === 'mod_queue', 'has-voted': question.voted, pinned: question.is_pinned, archived: question.state === 'archived', managing: isManaging}")
	.moderation-block(v-if="question.state === 'mod_queue'")
		bunt-icon-button(:disabled="!isManaging || actionInProgress", :aria-label="isManaging ? $t('Approve question') : $t('Awaiting approval')", @click="doAction('approve')") {{ isManaging ? 'eye-check' : 'eye-off' }}
	.votes(v-else, :class="{voting}", :aria-busy="voting ? 'true' : null", @click="vote")
		.mdi.mdi-menu-up.upvote(v-if="!isManaging")
		.vote-count {{ question.score }}
		| {{ $t('Votes') }}
	.content
		.question-text {{ question.content }}
		.error-message(v-if="errorMessage", role="alert") {{ errorMessage }}
	menu-dropdown(v-if="isManaging && hasPermission('room:question.moderate')", v-model="showModerationMenu", strategy="fixed")
		template(#button="{toggle}")
			bunt-icon-button#btn-menu-toggle(@click="toggle") dots-vertical
		template(#menu)
			.approve-question(v-if="question.state === 'mod_queue'", @click="doAction('approve')") {{ $t('approve') }}
			.pin-question(v-if="question.state === 'visible' && !question.is_pinned", @click="doAction('pin')") {{ $t('pin') }}
			.unpin-question(v-if="question.state === 'visible' && question.is_pinned", @click="doAction('unpin')") {{ $t('unpin') }}
			.archive-question(v-if="question.state !== 'archived'", @click="doAction('archive')") {{ $t('archive') }}
			.unarchive-question(v-if="question.state === 'archived'", @click="doAction('unarchive')") {{ $t('unarchive') }}
			.delete-question(@click="requestDelete") {{ $t('delete') }}
	confirm-prompt(
		:open="showDeletePrompt",
		:title="$t('Delete this question?')",
		:message="$t('This will permanently delete the question.')",
		:confirm-label="$t('delete')",
		:cancel-label="$t('Cancel')",
		@close="showDeletePrompt = false",
		@confirm="confirmDelete"
	)
</template>
<script>
import { mapGetters } from 'vuex'
import ConfirmPrompt from 'components/ConfirmPrompt'
import MenuDropdown from 'components/MenuDropdown'

export default {
	components: { ConfirmPrompt, MenuDropdown },
	props: {
		question: Object
	},
	inject: {
		isManaging: {
			default: false
		}
	},
	data() {
		return {
			showModerationMenu: false,
			showDeletePrompt: false,
			voting: false,
			actionInProgress: false,
			errorMessage: null
		}
	},
	computed: {
		...mapGetters(['hasPermission'])
	},
	created() {},
	mounted() {
		this.$nextTick(() => {
		})
	},
	methods: {
		getErrorMessage(error, action) {
			const code = error?.apiError?.code
			if (code === 'question.inactive') {
				return this.$t('Questions are currently disabled.')
			}
			if (code === 'question.not_found') {
				return this.$t('This question is no longer available.')
			}
			if (code === 'protocol.denied') {
				return this.$t('You do not have permission to perform this action.')
			}
			if (action === 'vote') {
				return this.$t('Could not update your vote. Please try again.')
			}
			return this.$t('Could not update this question. Please try again.')
		},
		async vote() {
			if (this.isManaging || this.voting || !this.hasPermission('room:question.vote')) return
			this.voting = true
			this.errorMessage = null
			try {
				await this.$store.dispatch('question/vote', this.question)
			} catch (error) {
				console.error('Failed to vote on question', error)
				this.errorMessage = this.getErrorMessage(error, 'vote')
			} finally {
				this.voting = false
			}
		},
		requestDelete() {
			this.showModerationMenu = false
			this.showDeletePrompt = true
		},
		async confirmDelete() {
			this.showDeletePrompt = false
			await this.doAction('delete')
		},
		async doAction(action) {
			if (this.actionInProgress) return
			this.actionInProgress = true
			this.errorMessage = null
			try {
				await this.$store.dispatch(`question/${action}Question`, this.question)
			} catch (error) {
				console.error(`Failed to ${action} question`, error)
				this.errorMessage = this.getErrorMessage(error, action)
			} finally {
				this.actionInProgress = false
				this.showModerationMenu = false
			}
		}
	}
}
</script>
<style lang="stylus">
.c-question
	flex: none
	display: flex
	align-items: center
	border-bottom: border-separator()
	position: relative
	min-height: 72px
	.moderation-block
		flex: none
		width: 56px
		box-sizing: border-box
		display: flex
		align-items: center
		justify-content: center
		.bunt-icon-button
			icon-button-style(style: clear)
			height: 48px
			line-height: @height
			width: @height
			.bunt-icon
				color: $clr-deep-orange-800
				font-size: 28px
				height: 48px
				line-height: @height
				opacity: 1
	.votes
		flex: none
		width: 56px
		box-sizing: border-box
		display: flex
		flex-direction: column
		align-items: center
		padding: 8px
		color: $clr-secondary-text-light
		text-transform: uppercase
		font-size: 12px
		cursor: pointer
		user-select: none
		.mdi
			font-size: 38px
			line-height: 8px
		.vote-count
			font-family: 'Open Sans'
			font-weight: 200
			font-size: 32px
			line-height: 32px
			color: $clr-primary-text-light
			// TODO scaling for digits
		&.voting
			opacity: 0.5
			pointer-events: none
			cursor: default
	.content
		flex: auto
		margin: 8px
		.error-message
			color: $clr-danger
			font-size: 12px
			margin-top: 4px
	&.queued
		$clr-queued = alpha($clr-black, .05)
		background: repeating-linear-gradient(-45deg, transparent, transparent 10px, $clr-queued 10px, $clr-queued 20px, transparent 20px)
	&.has-voted
		.votes
			color: $clr-green-700
			.vote-count
				color: $clr-green-800
	&.pinned
		border: 4px solid var(--clr-primary)
		border-bottom: border-separator()
		border-top: none
	&.archived
		background-color: $clr-grey-200
		color: $clr-disabled-text-light
		.votes, .vote-count
			color: $clr-disabled-text-light
		&::after
			content: 'archived'
			display: block
			position: absolute
			right: 8px
			top: 8px
			font-size: 12px
			color: $clr-secondary-text-light
			font-weight: 600
	.c-menu-dropdown
		position: absolute
		top: 4px
		right: 4px
		z-index: 102
		#btn-menu-toggle
			display: none
			icon-button-style()
			background-color: $clr-white
		.delete-question
			color: $clr-danger
			&:hover
				background-color: $clr-danger
				color: $clr-primary-text-dark
	&.managing
		position: relative
		.votes
			pointer-events: none
		&:hover
			background-color: $clr-grey-100
			#btn-menu-toggle
				display: block
</style>
