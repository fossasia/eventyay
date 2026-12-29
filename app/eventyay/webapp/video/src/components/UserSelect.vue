<template lang="pug">
.c-user-select
	.search-bar
		bunt-input-outline-container
			template(#default="{focus, blur}")
				.search-field
					.selected-user(v-for="user of selectedUsers")
						avatar(:user="user", :size="20")
						.display-name
							| {{ user.profile.display_name }}
							.ui-badge(v-for="badge in user.badges") {{ badge }}
						bunt-icon-button(@click="removeUser(user)") close
					input(ref="input", name="search", v-model="search", @focus="focus", @blur="blur", autofocus, autocomplete="off")
		bunt-button(@click="submit") {{ buttonLabel }}
	scrollbars.search-results(y)
		.user(v-for="user of results", :key="user.id", :class="{selected: isSelected(user), inactive: user.inactive}", @click="addUser(user)")
			avatar(:user="user", :size="36")
			.display-name
				| {{ user.profile.display_name }}
				.ui-badge(v-for="badge in user.badges") {{ badge }}
				span.inactive-label(v-if="user.moderation_state === 'banned'") {{ $t('banned') }}
				span.inactive-label(v-else-if="user.moderation_state === 'silenced'") {{ $t('silenced') }}
				span.inactive-label(v-else-if="user.inactive") {{ $t('inactive') }}
		.no-results(v-if="failed", role="alert")
			span {{ $t('An error occurred. Please try again.') }}
			bunt-button(@click="retryPage") {{ $t('Retry') }}
		.no-results(v-else-if="!loading && !nextPage && !results.length")
			span(v-if="minimumSearchChars", v-text="$t('Enter at least {{count}} characters to search.', {count: minimumSearchChars})")
			span(v-if="!minimumSearchChars") {{ $t('No people found. People with a private profile may not be listed.') }}
		infinite-scroll(v-if="nextPage && !failed", :loading="loading", @load="loadPage")
</template>
<script>
// USAGE
// user-select(button-label="create", @selected="doSomethingWithUserArray", :exclude=['optional', 'idlist'])

// TODO
// - delete user on backspace when input empty
// - rewrite with contenteditable?
// - debounce search
// - search placeholder
import api from 'lib/api'
import Avatar from 'components/Avatar'
import InfiniteScroll from './InfiniteScroll'

export default {
	components: { Avatar, InfiniteScroll },
	props: {
		buttonLabel: {
			type: String,
			required: true
		},
		exclude: {
			type: Array,
			required: false,
			default: () => []
		},
	},
	emits: ['selected'],
	data() {
		return {
			selectedUsers: [],
			search: '',
			results: [],
			loading: false,
			failed: false,
			nextPage: null,
			minimumSearchChars: 0,
			searchSequence: 0
		}
	},
	watch: {
		search() {
			this.reloadResults()
		}
	},
	created() {
		this.reloadResults()
	},
	methods: {
		async reloadResults() {
			this.searchSequence += 1
			this.loading = false
			this.failed = false
			this.results = []
			this.minimumSearchChars = 0
			this.nextPage = 1
			await this.loadPage()
		},
		async loadPage() {
			if (!this.nextPage || this.loading || this.failed) return
			this.loading = true
			this.failed = false
			const sequence = this.searchSequence
			const search = this.search
			const page = this.nextPage
			try {
				const newPage = (await api.call('user.list.search', {
					search_term: search,
					page,
					include_banned: false,
				}))
				if (sequence !== this.searchSequence || search !== this.search) return
				this.minimumSearchChars = newPage.minimumSearchChars || 0
				const incoming = newPage.results.filter(e => !this.exclude.includes(e.id))
				if (page === 1) {
					const seen = new Set()
					this.results = incoming.filter(e => {
						if (seen.has(e.id)) return false
						seen.add(e.id)
						return true
					})
				} else {
					const seen = new Set(this.results.map(e => e.id))
					this.results.push(...incoming.filter(e => {
						if (seen.has(e.id)) return false
						seen.add(e.id)
						return true
					}))
				}
				this.nextPage = newPage.isLastPage ? null : page + 1
			} catch (error) {
				console.error('Failed to search for people', error)
				if (sequence === this.searchSequence) {
					this.failed = true
					if (page === 1) this.results = []
				}
			} finally {
				if (sequence === this.searchSequence) {
					this.loading = false
				}
			}
		},
		retryPage() {
			if (!this.failed || this.loading) return
			this.failed = false
			return this.loadPage()
		},
		addUser(user) {
			if (this.isSelected(user)) return this.removeUser(user)
			this.selectedUsers.push(user)
			this.$refs.input.focus()
			this.$refs.input.select()
		},
		removeUser(user) {
			const index = this.selectedUsers.indexOf(user)
			if (index > -1) {
				this.selectedUsers.splice(index, 1)
			}
			this.$refs.input.focus()
			this.$refs.input.select()
		},
		submit() {
			this.$emit('selected', this.selectedUsers)
		},
		isSelected(user) {
			return this.selectedUsers.some(u => u.id === user.id)
		}
	}
}
</script>
<style lang="stylus">
.c-user-select
	min-height: 0
	display: flex
	flex-direction: column
	.search-bar
		margin: 8px 16px
		display: flex
		.bunt-input-outline-container
			flex: auto
			margin-right: 8px
			padding: 0
	.search-field
		flex: auto
		display: flex
		align-items: center
		flex-wrap: wrap
		padding-left: 4px
		.selected-user
			flex: none
			display: flex
			align-items: center
			padding: 4px
			margin: 4px 4px 4px 0
			background-color: var(--clr-primary)
			border-radius: 14px
			color: var(--clr-input-primary-fg)
			// font-weight: 500
			// &:first-child
			// 	margin-top: 4px
			&:nth-last-child(2)
				margin-right: 4px
			.c-avatar
				background-color: $clr-white
				border-radius: 50%
			.display-name
				margin: 0 2px 0 4px
			.bunt-icon-button
				icon-button-style(color: $clr-primary-text-dark, style: clear)
				height: 20px
				width: @height
				.mdi
					font-size: 16px
		input
			flex: auto
			border: none
			outline: none
			height: 24px
			font-family: $font-stack
			font-size: 16px
			font-weight: 400
			margin-left: -4px
			padding: 6px 8px 6px 12px
	.bunt-button
		themed-button-primary()
	.search-results
		flex: 1
		min-height: 0
		.no-results
			padding: 8px 16px
			color: $clr-secondary-text-light
		.user
			display: flex
			align-items: center
			cursor: pointer
			padding: 2px 8px
			&:not(:last-child)
				border-bottom: border-separator()
			&:hover
				background-color: $clr-grey-100
			.c-avatar
				flex: none
				border-radius: 50%
				border: 4px solid transparent
			.display-name
				flex: auto
				margin-left: 8px
				ellipsis()
			&.inactive
				opacity: 0.7
				.inactive-label
					color: $clr-secondary-text-light
					font-size: 12px
					display: block
			&.selected
				.c-avatar
					border: 4px solid $clr-success
				&::after
					flex: none
					content: '\F012C'
					display: inline-block
					font: normal normal normal 24px/1 "Material Design Icons"
					color: $clr-success
					margin-right: 8px
</style>
