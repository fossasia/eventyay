<template lang="pug">
.navigation-button(v-if="hasModuleNav")
	a.header-nav.btn.btn-outline-success(:href="homeUrl", v-if="homeUrl")
		i.fa.fa-home
		| {{ $t('Home') }}
	a.header-nav.btn.btn-outline-success(:href="ticketUrl", v-if="ticketUrl")
		i.fa.fa-ticket
		| {{ $t('Tickets') }}
	a.header-nav.btn.btn-outline-success(:href="talkUrl", v-if="talkUrl")
		i.fa.fa-group
		| {{ $t('Talks') }}
	a.header-nav.btn.btn-outline-success.active(:href="videoUrl")
		i.fa.fa-video-camera
		| {{ $t('Videos') }}
</template>

<script>
export default {
	name: 'OrganiserModuleNav',
	computed: {
		homeUrl() {
			return window.eventyay?.homeUrl || ''
		},
		ticketUrl() {
			return window.eventyay?.ticketUrl || ''
		},
		talkUrl() {
			return window.eventyay?.talkUrl || ''
		},
		videoUrl() {
			return window.eventyay?.videoUrl || '/video/event/'
		},
		hasModuleNav() {
			return Boolean(this.homeUrl || this.ticketUrl || this.talkUrl)
		}
	}
}
</script>

<style lang="stylus">
.navigation-button
	display: inline-flex
	flex-wrap: wrap
	align-items: center
	justify-content: flex-end
	gap: 8px
	margin-left: auto
	min-width: 0

	a.header-nav.btn
		display: inline-flex
		align-items: center
		gap: 6px
		border: 1px solid var(--color-primary-hover, #1a69a4)
		background-color: #ffffff
		background-image: none
		color: var(--color-primary, #2185d0)
		font-size: 16px
		font-weight: normal
		border-radius: 0
		padding: 7px 7px
		box-shadow: none
		text-decoration: none
		line-height: 20px
		transition: background-color 0.15s ease, border-color 0.15s ease, color 0.15s ease
		white-space: nowrap

		i, .fa
			font-size: 14px
			color: inherit

		&:hover, &:focus, &:active, &.active
			background-color: var(--color-primary, #2185d0)
			background-image: none
			border-color: var(--color-primary-hover, #1a69a4)
			color: #ffffff
			box-shadow: none
			text-decoration: none

			i, .fa
				color: #ffffff
</style>
