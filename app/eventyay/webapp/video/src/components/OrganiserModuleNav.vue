<template lang="pug">
.navigation-button.c-organiser-module-nav(v-if="hasModuleNav")
	a.header-nav.btn.btn-outline-success(:href="homeUrl", v-if="showHome && homeUrl")
		i.fa.fa-home
		span {{ $t('Home') }}
	a.header-nav.btn.btn-outline-success(:href="ticketUrl", v-if="showTickets && ticketUrl")
		i.fa.fa-ticket
		span {{ $t('Tickets') }}
	a.header-nav.btn.btn-outline-success(:href="talkUrl", v-if="showTalks && talkUrl")
		i.fa.fa-group
		span {{ $t('Talks') }}
	a.header-nav.btn.btn-outline-success.active(:href="videoUrl", v-if="showVideos && videoUrl")
		i.fa.fa-video-camera
		span {{ $t('Videos') }}
</template>

<script>
export default {
	name: 'OrganiserModuleNav',
	computed: {
		moduleNav() {
			return window.eventyay?.moduleNav || {}
		},
		showHome() {
			return Boolean(this.moduleNav.home)
		},
		showTickets() {
			return Boolean(this.moduleNav.tickets)
		},
		showTalks() {
			return Boolean(this.moduleNav.talks)
		},
		showVideos() {
			return Boolean(this.moduleNav.videos)
		},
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
			return window.eventyay?.videoUrl || ''
		},
		hasModuleNav() {
			return (
				(this.showHome && this.homeUrl)
				|| (this.showTickets && this.ticketUrl)
				|| (this.showTalks && this.talkUrl)
				|| (this.showVideos && this.videoUrl)
			)
		}
	}
}
</script>

<style lang="stylus">
.v-app .navigation-button.c-organiser-module-nav,
.navigation-button.c-organiser-module-nav
	display: inline-flex
	flex-direction: row
	flex-wrap: nowrap
	align-items: stretch
	justify-content: flex-end
	gap: 8px
	margin-left: auto
	flex: none
	min-width: auto
	width: auto
	max-width: none
	box-sizing: border-box
	+below('s')
		display: grid
		grid-template-columns: repeat(2, minmax(0, 1fr))
		grid-auto-flow: row
		gap: 8px
		width: 100%
		max-width: 100%
		min-width: 0
		margin-left: 0
		margin-bottom: 10px

	a.header-nav.btn
		display: inline-flex
		flex-direction: row
		align-items: center
		justify-content: center
		gap: 6px
		flex: 0 0 auto
		border: 1px solid var(--color-primary-hover, #1a69a4)
		background-color: #ffffff
		background-image: none
		color: var(--color-primary, #2185d0)
		font-size: 16px
		font-weight: normal
		border-radius: 0
		padding: 7px 12px
		box-shadow: none
		text-decoration: none
		line-height: 20px
		box-sizing: border-box
		min-width: auto
		outline: none
		transition: background-color 0.15s ease, border-color 0.15s ease, color 0.15s ease
		white-space: nowrap
		+below('s')
			width: 100%
			flex: none
			min-width: 0
			max-width: none
			padding: 10px 8px
			font-size: 14px
			line-height: 18px
			gap: 5px

		i, .fa
			font-size: 14px
			color: inherit
			flex: none
			+below('s')
				font-size: 14px

		span
			flex: none
			overflow: visible
			text-overflow: clip
			+below('s')
				min-width: 0
				overflow: hidden
				text-overflow: ellipsis

		&:hover, &:focus, &:focus-visible, &:active, &.active
			background-color: var(--color-primary, #2185d0)
			background-image: none
			border-color: var(--color-primary-hover, #1a69a4)
			color: #ffffff
			box-shadow: none
			text-decoration: none
			outline: none

			i, .fa
				color: #ffffff

.ui-page-header > .navigation-button.c-organiser-module-nav,
.manage-room-header > .navigation-button.c-organiser-module-nav,
.overview-header .navigation > .navigation-button.c-organiser-module-nav
	flex: 1 1 100%
	width: 100%
	max-width: 100%
	margin: 8px 0 0
	justify-content: flex-end
</style>
