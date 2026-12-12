<template lang="pug">
.c-pagination-bar
	nav.pagination-container
		ul.pagination
			li(v-if="totalPages > 1 && page > 1")
				button.page-link(
					type="button",
					:disabled="loading",
					@click="$emit('update:page', page - 1)",
					:aria-label="$t('Previous page')"
				)
					span «
			li.page-current
				span.page-link
					slot(name="summary")
						template(v-if="total > 0") {{ $t('Page') }} {{ page }} {{ $t('of') }} {{ totalPages }} ({{ total }} {{ $t('elements') }})
						template(v-else) 0 {{ $t('elements') }}
			li(v-if="totalPages > 1 && page < totalPages")
				button.page-link(
					type="button",
					:disabled="loading",
					@click="$emit('update:page', page + 1)",
					:aria-label="$t('Next page')"
				)
					span »
		.clearfix.page-size-links
			small {{ $t('Show per page:') }}
			template(v-for="(size, index) in [25, 50, 100]", :key="size")
				span.page-size-sep(v-if="index > 0") |
				button.page-size-link(
					type="button",
					:class="{active: pageSize === size}",
					@click="$emit('update:pageSize', size)"
				)
					strong(v-if="pageSize === size") {{ size }}
					template(v-else) {{ size }}
</template>
<script setup>
defineProps({
	page: { type: Number, required: true },
	totalPages: { type: Number, required: true },
	total: { type: Number, required: true },
	pageSize: { type: Number, required: true },
	loading: Boolean
})
defineEmits(['update:page', 'update:pageSize'])
</script>
<style lang="stylus">
.c-pagination-bar
	flex: none
	display: flex
	justify-content: center
	padding: 12px 44px 16px 44px
	background-color: transparent
	border-top: none
	+below('m')
		padding: 12px 16px 16px 16px

	.pagination-container
		display: flex
		flex-direction: column
		align-items: center
		text-align: center
		gap: 6px
		margin: 0 0 4px 0
		width: auto

	.pagination
		display: inline-flex
		align-items: stretch
		list-style: none
		margin: 0
		padding: 0
		border-radius: 4px
		font-size: 0

		> li
			display: inline-flex
			vertical-align: middle

			> .page-link,
			> button.page-link,
			> span.page-link
				display: inline-flex
				align-items: center
				justify-content: center
				box-sizing: border-box
				height: 32px
				min-height: 32px
				max-height: 32px
				padding: 0 12px
				margin: 0 0 0 -1px
				border: 1px solid #dddddd
				background-color: #ffffff
				color: #337ab7
				font-size: 14px
				font-weight: normal
				font-family: inherit
				line-height: 20px
				text-decoration: none
				cursor: pointer
				appearance: none
				border-radius: 0
				outline: none

				&:hover:not(:disabled)
					background-color: #eeeeee
					color: #23527c
					z-index: 2

				&:focus-visible
					outline: 2px solid $clr-primary
					outline-offset: -2px

				&:disabled
					color: #777777
					cursor: not-allowed
					background-color: #ffffff

			&:first-child > .page-link,
			&:first-child > button.page-link,
			&:first-child > span.page-link
				margin-left: 0
				border-top-left-radius: 4px
				border-bottom-left-radius: 4px

			&:last-child > .page-link,
			&:last-child > button.page-link,
			&:last-child > span.page-link
				border-top-right-radius: 4px
				border-bottom-right-radius: 4px

			&.page-current > .page-link,
			&.page-current > span.page-link
				background-color: #ffffff
				color: #777777
				cursor: default
				z-index: 1

	.page-size-links
		display: flex
		align-items: center
		justify-content: center
		flex-wrap: wrap
		gap: 4px
		font-size: 12px
		color: #555555
		line-height: 1.5
		clear: both

		small
			margin-right: 4px
			font-size: 12px
			color: #555555

		.page-size-sep
			color: #999999
			margin: 0 2px

		.page-size-link
			appearance: none
			border: none
			background: transparent
			padding: 0
			color: #337ab7
			font-size: 12px
			cursor: pointer
			text-decoration: none
			line-height: inherit

			&:hover
				color: #23527c
				text-decoration: underline

			&.active,
			&:has(strong)
				color: #333333
				cursor: default
				text-decoration: none
				pointer-events: none

			strong
				font-weight: 700
				color: #333333
</style>
