<template lang="pug">
.c-user-select
	.search-bar
		.search-field(:class="{focused: searchFocused}", @click="focusInput")
			span.mdi.mdi-magnify.search-icon(aria-hidden="true")
			.selected-user(v-for="user of selectedUsers", :key="user.id")
				avatar(:user="user", :size="20")
				.display-name
					| {{ user.profile.display_name }}
					.ui-badge(v-for="badge in user.badges") {{ badge }}
				bunt-icon-button(@click.stop="removeUser(user)", :aria-label="$t('Remove')") close
			input(ref="input", type="search", role="searchbox", name="search", v-model="search", :placeholder="effectivePlaceholder", :aria-label="effectivePlaceholder", @focus="searchFocused = true", @blur="searchFocused = false", autofocus, autocomplete="off")
			bunt-icon-button.btn-clear-search(v-if="search", :aria-label="$t('Clear search')", @click.stop="clearSearch") close
		bunt-button(:disabled="selectedUsers.length === 0", @click="submit") {{ buttonLabel }}
	scrollbars.search-results(y)
		.user(v-for="user of results", :key="user.id", :class="{selected: isSelected(user), inactive: user.inactive}", @click="addUser(user)")
			avatar(:user="user", :size="36")
			.display-name
				| {{ user.profile.display_name }}
				.ui-badge(v-for="badge in user.badges") {{ badge }}
				span.inactive-label(v-if="user.moderation_state === 'banned'") {{ $t('banned') }}
				span.inactive-label(v-else-if="user.moderation_state === 'silenced'") {{ $t('silenced') }}
				span.inactive-label(v-else-if="user.inactive") {{ $t('inactive') }}
		.status-message.error(v-if="error") {{ error }}
		.status-message.empty(v-else-if="!loading && hasLoaded && results.length === 0") {{ $t('No users found.') }}
		.status-message.loading(v-if="loading && results.length === 0")
			bunt-progress-circular(size="small", role="status", :aria-label="$t('Loading')")
		infinite-scroll(v-if="nextPage && !error", :loading="loading", @load="loadPage()")
</template>
<script>
// USAGE
// user-select(button-label="create", @selected="doSomethingWithUserArray", :exclude=['optional', 'idlist'])

// TODO
// - delete user on backspace when input empty
// - rewrite with contenteditable?
import api from 'lib/api'
import Avatar from 'components/Avatar'
import InfiniteScroll from './InfiniteScroll'

const SEARCH_DEBOUNCE_MS = 250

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
		placeholder: {
			type: String,
			required: false,
			default: ''
		},
	},
	emits: ['selected'],
	data() {
		return {
			selectedUsers: [],
			search: '',
			searchFocused: false,
			results: [],
			loading: false,
			hasLoaded: false,
			error: null,
			nextPage: null,
			searchTimeout: null,
			searchRequestSequence: 0,
			activeSearchSequence: 0
		}
	},
	computed: {
		effectivePlaceholder() {
			return this.placeholder || this.$t('Search users')
		}
	},
	watch: {
		search() {
			this.error = null
			this.scheduleReload()
		}
	},
	created() {
		this.reloadResults(++this.searchRequestSequence)
	},
	unmounted() {
		window.clearTimeout(this.searchTimeout)
		this.searchRequestSequence++
	},
	methods: {
		focusInput() {
			this.$refs.input?.focus()
		},
		clearSearch() {
			this.search = ''
			this.$refs.input?.focus()
		},
		scheduleReload() {
			window.clearTimeout(this.searchTimeout)
			const sequence = ++this.searchRequestSequence
			this.loading = false
			this.nextPage = null
			this.searchTimeout = window.setTimeout(() => {
				this.reloadResults(sequence)
			}, SEARCH_DEBOUNCE_MS)
		},
		async reloadResults(sequence = ++this.searchRequestSequence) {
			this.loading = false
			this.results = []
			this.nextPage = 1
			this.hasLoaded = false
			this.error = null
			await this.loadPage(sequence)
		},
		async loadPage(sequence = this.searchRequestSequence) {
			if (!this.nextPage || (this.loading && this.activeSearchSequence === sequence)) return
			this.loading = true
			this.activeSearchSequence = sequence
			const search = this.search.trim()
			const page = this.nextPage
			try {
				const newPage = await api.call('user.list.search', {
					search_term: search,
					page,
					include_banned: false,
				})
				if (sequence !== this.searchRequestSequence) return
				const pageResults = Array.isArray(newPage?.results) ? newPage.results : []
				this.results.push(...pageResults.filter(e => !this.exclude.includes(e.id)))
				this.nextPage = newPage?.isLastPage ? null : page + 1
				this.hasLoaded = true
			} catch (error) {
				if (sequence !== this.searchRequestSequence) return
				console.error('UserSelect: failed to search users', error)
				this.error = this.$t('Could not load users. Please try again.')
				this.nextPage = null
			} finally {
				if (sequence === this.searchRequestSequence) {
					this.loading = false
				}
			}
		},
		addUser(user) {
			if (this.isSelected(user)) return this.removeUser(user)
			this.selectedUsers.push(user)
			this.$refs.input?.focus()
			this.$refs.input?.select()
		},
		removeUser(user) {
			const index = this.selectedUsers.findIndex(u => u.id === user.id)
			if (index > -1) {
				this.selectedUsers.splice(index, 1)
			}
			this.$refs.input?.focus()
			this.$refs.input?.select()
		},
		submit() {
			if (this.selectedUsers.length === 0) return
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
		align-items: center
		gap: 8px
	.search-field
		flex: 1 1 auto
		min-width: 0
		min-height: 38px
		display: flex
		align-items: center
		flex-wrap: wrap
		gap: 4px
		padding: 4px 6px 4px 10px
		box-sizing: border-box
		border: 1px solid #c0c0c0
		border-radius: 4px
		background-color: $clr-white
		cursor: text
		transition: border-color 0.15s ease, box-shadow 0.15s ease
		&.focused
			border-color: var(--clr-primary, #2185d0)
			box-shadow: 0 0 0 1px var(--clr-primary, #2185d0)
		.search-icon
			flex: none
			font-size: 18px
			color: $clr-secondary-text-light
			margin-right: 2px
			line-height: 1
		.selected-user
			flex: none
			display: flex
			align-items: center
			padding: 2px 4px
			background-color: var(--clr-primary)
			border-radius: 14px
			color: var(--clr-input-primary-fg)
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
			flex: 1 1 120px
			min-width: 80px
			border: none
			outline: none
			background: transparent
			height: 28px
			font-family: $font-stack
			font-size: 14px
			font-weight: 400
			padding: 2px 4px
			color: $clr-primary-text-light
			&::placeholder
				color: $clr-secondary-text-light
		.btn-clear-search
			flex: none
			icon-button-style(color: $clr-secondary-text-light, style: clear)
			height: 24px
			width: 24px
			.mdi
				font-size: 16px
	.bunt-button
		themed-button-primary()
		flex: none
	.search-results
		flex: 1
		min-height: 0
		.status-message
			display: flex
			align-items: center
			justify-content: center
			padding: 24px 16px
			font-size: 14px
			color: $clr-secondary-text-light
			&.error
				color: $clr-danger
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
