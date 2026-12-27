<template lang="pug">
.c-avatar(:style="{'--avatar-size': size + 'px'}", :class="{deleted: user.deleted}")
	img(v-if="imageUrl", :src="imageUrl", alt="")
	.default-avatar(v-else, aria-hidden="true")
		i.fa.fa-user
</template>
<script>
export default {
	props: {
		user: Object,
		size: Number
	},
	computed: {
		imageUrl() {
			return this.user.profile?.avatar?.url
		}
	}
}
</script>
<style lang="stylus">
.c-avatar
	display: flex
	align-items: center
	justify-content: center
	flex-shrink: 0
	&.deleted
		opacity: 0.2
	img, .default-avatar
		width: var(--avatar-size)
		height: var(--avatar-size)
		border-radius: 50%
	.default-avatar
		display: flex
		align-items: center
		justify-content: center
		background-color: #e9ecef
		color: #6c757d
		font-size: calc(var(--avatar-size) * 0.52)
</style>
