<template lang="pug">
.c-avatar(:style="{'--avatar-size': size + 'px'}", :class="{deleted: user.deleted}")
	img(v-if="imageUrl", :src="imageUrl")
	identicon(v-else, :user="user")
</template>
<script>
import Identicon from 'components/Identicon'
import { getUploadedAvatarUrl } from 'lib/avatar'

export default {
	components: { Identicon },
	props: {
		user: Object,
		size: Number
	},
	computed: {
		imageUrl() {
			return getUploadedAvatarUrl(this.user.profile)
		}
	}
}
</script>
<style lang="stylus">
.c-avatar
	display: flex
	&.deleted
		opacity: 0.2
	img, .c-identicon
		width: var(--avatar-size)
		height: var(--avatar-size)
	img
		border-radius: 50%
</style>
