<template lang="pug">
.c-admin-kiosk
	.ui-page-header
		h2 {{ $t('Kiosks') }}
		organiser-module-nav
		.actions
			bunt-link-button.btn-create(:to="{name: 'admin:kiosks:new'}") {{ $t('Create a new kiosk') }}
			bunt-input.search(name="search", :placeholder="$t('Search kiosks')", icon="search", v-model="search")
	.error(v-if="loadError")
		span {{ $t('Failed to load kiosks.') }}
		bunt-button(@click="loadKiosks") {{ $t('Retry') }}
	.kiosks-list(v-else-if="kiosks")
		.header
			.name {{ $t('Name') }}
			.room {{ $t('Room') }}
			.actions-col {{ $t('Launch') }}
		.tbody(v-if="filteredKiosks", v-scrollbar.y="")
			.kiosk.table-row(v-for="kiosk of filteredKiosks", :key="kiosk.id")
				router-link.kiosk-info(:to="{name: 'admin:kiosks:item', params: {kioskId: kiosk.id}}")
					.name {{ kiosk.profile.display_name }}
					.room {{ roomsLookup[kiosk.profile.room_id] ? roomsLookup[kiosk.profile.room_id].name : '' }}
				.actions-col
					a.open-link(v-if="kiosk.token", :href="getKioskLoginUrl(kiosk)", target="_blank", rel="noopener", :title="$t('Open kiosk in new tab')", @click.stop)
						i.mdi.mdi-open-in-new
</template>
<script>
import { mapGetters, mapState } from 'vuex'
import api from 'lib/api'
import fuzzysearch from 'lib/fuzzysearch'
import OrganiserModuleNav from 'components/OrganiserModuleNav'

export default {
	name: 'AdminKiosks',
	components: { OrganiserModuleNav },
	data() {
		return {
			kiosks: null,
			search: '',
			loadError: false,
			_unwatchConnected: null,
			_isUnmounted: false
		}
	},
	computed: {
		...mapGetters(['roomsLookup']),
		filteredKiosks() {
			if (!this.kiosks) return
			if (!this.search) return this.kiosks
			return this.kiosks.filter(kiosk => kiosk.id === this.search.trim() || fuzzysearch(this.search.toLowerCase(), kiosk.profile.display_name.toLowerCase()))
		}
	},
	async created() {
		await this.loadKiosks()
		if (!this.kiosks && !this.loadError) {
			this.watchConnectedForLoad()
		}
	},
	beforeUnmount() {
		this._isUnmounted = true
		this.clearConnectedWatcher()
	},
	methods: {
		clearConnectedWatcher() {
			if (!this._unwatchConnected) return
			this._unwatchConnected()
			this._unwatchConnected = null
		},
		watchConnectedForLoad() {
			if (this._unwatchConnected || this._isUnmounted) return
			this._unwatchConnected = this.$store.watch(
				state => state.connected,
				(connected) => {
					if (connected && !this.kiosks && !this.loadError) {
						this.loadKiosks()
					}
				}
			)
		},
		async loadKiosks() {
			if (this._isUnmounted) return
			this.loadError = false
			try {
				this.kiosks = (await api.call('user.list', {type: 'kiosk'})).results
				this.clearConnectedWatcher()
			} catch (error) {
				if (this._isUnmounted) return
				console.error('Failed to load kiosks', error)
				this.loadError = true
			}
		},
		getKioskLoginUrl(kiosk) {
			if (!kiosk?.token) return ''
			return `${window.location.origin}/login/${kiosk.token}`
		}
	}
}
</script>
<style lang="stylus">
@import 'flex-table'

.c-admin-kiosk
	display: flex
	flex-direction: column
	min-height: 0
	background-color: $clr-white
	.ui-page-header
		.actions
			.btn-create
				themed-button-primary()
	.kiosks-list
		flex-table()
		.kiosk
			display: flex
			align-items: center
			color: $clr-primary-text-light
			padding-right: 8px
		.kiosk-info
			display: flex
			flex: 1
			align-items: center
			color: inherit
			text-decoration: none
			min-width: 0
		.name, .room
			flex: 1
			ellipsis()
		.actions-col
			flex: 0 0 60px
			display: flex
			align-items: center
			justify-content: flex-end
			.open-link
				display: flex
				align-items: center
				justify-content: center
				width: 32px
				height: 32px
				border-radius: 4px
				color: $clr-primary
				text-decoration: none
				transition: background-color 0.15s ease
				&:hover
					background-color: $clr-grey-200
				.mdi
					font-size: 18px
</style>