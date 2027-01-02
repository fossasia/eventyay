<template lang="pug">
.c-questions
	.deactivated(v-if="!module.config.active")
		| {{ $t('Questions are currently disabled.') }}
	template(v-else)
		.asking-form(v-if="showAskingForm")
			bunt-input-outline-container(:label="$t('Your question')")
				template(#default="{focus, blur}")
					textarea(v-model="question", :disabled="submitting", :maxlength="maxQuestionLength", @focus="focus", @blur="blur", @input="submitError = null")
			.error-message(v-if="submitError", role="alert") {{ submitError }}
			.actions
				bunt-button#btn-cancel(:disabled="submitting", @click="cancelAsking") {{ $t('cancel') }}
				bunt-button#btn-submit-question(:disabled="!canSubmit", :loading="submitting", @click="submitQuestion") {{ $t('Submit your question') }}
		template(v-else-if="!isManaging")
			bunt-button#btn-ask-question(v-if="hasPermission('room:question.ask')", @click="openAskingForm") {{ $t('Ask a Question') }}
			//- v-else ?
	.questions(v-if="questions && module.config.active", :class="{'can-vote': hasPermission('room:question.vote')}", v-scrollbar.y="")
		.empty-placeholder(v-if="sortedQuestions.length === 0") {{ $t('No questions yet, why not ask one?') }}
		question(v-for="question of sortedQuestions", :question="question", :key="question.id")
	connection-lost-prompt(v-if="showInputConnectionLost", inline)
</template>
<script>
import { mapState, mapGetters } from 'vuex'
import Question from './Question'
import ConnectionLostPrompt from 'components/ConnectionLostPrompt'

const MAX_QUESTION_LENGTH = 1000

export default {
	components: { Question, ConnectionLostPrompt },
	props: {
		module: {
			type: Object,
			required: true
		}
	},
	inject: {
		isManaging: {
			default: false
		}
	},
	emits: ['change'],
	data() {
		return {
			question: '',
			showAskingForm: false,
			hasLoaded: false,
			questionQueued: false,
			submitting: false,
			submitError: null,
			submitToken: 0
		}
	},
	computed: {
		...mapState(['connected', 'offlineInput']),
		showInputConnectionLost() {
			return Boolean(this.offlineInput?.pendingRun)
		},
		...mapState('question', ['questions']),
		...mapGetters(['hasPermission']),
		maxQuestionLength() {
			return MAX_QUESTION_LENGTH
		},
		trimmedQuestion() {
			return this.question.trim()
		},
		canSubmit() {
			return Boolean(this.trimmedQuestion) && this.trimmedQuestion.length <= MAX_QUESTION_LENGTH && !this.submitting
		},
		sortedQuestions() {
			if (!this.questions) return
			let questions
			if (this.isManaging || !this.hasPermission('room:question.moderate')) {
				questions = this.questions.slice()
			} else {
				// filter questions for moderators looking at the list like a normal attendee
				questions = this.questions.filter(p => p.state === 'visible')
			}
			const weight = q => q.is_pinned * 10 + (q.state !== 'archived') + (q.state === 'mod_queue') // assume archived and mod_queue cannot be pinned
			questions.sort((a, b) =>
				weight(b) - weight(a) ||
				(this.isManaging ? b.score - a.score : 0) ||
				new Date(b.timestamp) - new Date(a.timestamp))
			return questions
		}
	},
	watch: {
		sortedQuestions() {
			// HACK suppress firing event on `question.list`
			if (this.hasLoaded) {
				this.$emit('change')
			} else {
				this.hasLoaded = true
			}
		}
	},
	methods: {
		openAskingForm() {
			this.submitToken += 1
			this.question = ''
			this.submitError = null
			this.questionQueued = false
			this.showAskingForm = true
		},
		cancelAsking() {
			this.submitToken += 1
			this.submitError = null
			this.questionQueued = false
			this.showAskingForm = false
		},
		getErrorMessage(error) {
			const code = error?.apiError?.code
			if (code === 'question.inactive') {
				return this.$t('Questions are currently disabled.')
			}
			if (code === 'question.empty') {
				return this.$t('Please enter a question.')
			}
			if (code === 'question.too_long') {
				return this.$t('Your question is too long.')
			}
			if (code === 'protocol.denied') {
				return this.$t('You do not have permission to ask a question.')
			}
			return this.$t('Could not submit your question. Please try again.')
		},
		async submitQuestion() {
			if (!this.canSubmit) return
			const token = ++this.submitToken
			this.submitting = true
			this.submitError = null
			try {
				const sent = await this.$store.dispatch('question/submitQuestion', {
					content: this.trimmedQuestion,
					onSuccess: () => {
						if (this.submitToken !== token) return
						this.question = ''
						this.showAskingForm = false
						this.questionQueued = false
						this.submitError = null
					},
					onError: (error) => {
						if (this.submitToken !== token) return
						console.error('Failed to submit question', error)
						this.submitError = this.getErrorMessage(error)
					}
				})
				if (!sent) {
					this.questionQueued = true
				}
			} catch {
				// Error is already handled in onError
			} finally {
				this.submitting = false
			}
		}
	}
}
</script>
<style lang="stylus">
.c-questions
	display: flex
	flex-direction: column
	position: relative
	min-height: 0
	flex: auto
	.deactivated
		text-align: center
		margin: 32px 0
		color: $clr-secondary-text-light
	#btn-ask-question
		themed-button-primary()
		margin: 16px 0
		padding: 0 32px
		align-self: center
	.empty-placeholder
		margin-top: 16px
		padding: 0 16px
		color: $clr-secondary-text-light
		align-self: center
	.asking-form
		margin: 8px 0
		padding: 0 8px
		display: flex
		flex-direction: column
		border-bottom: border-separator()
		.bunt-input-outline-container
			textarea
				background-color: transparent
				border: none
				outline: none
				resize: vertical
				min-height: 64px
				padding: 0 8px
				font-family: $font-stack
		.error-message
			color: $clr-danger
			font-size: 12px
			margin-top: 8px
		.actions
			align-self: flex-end
			margin: 16px 0
		#btn-cancel
			themed-button-secondary()
			margin: 0 16px
		#btn-submit-question
			themed-button-primary()
	.questions
		flex: auto
		min-height: 0
</style>
