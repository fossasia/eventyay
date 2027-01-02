<template lang="pug">
.language-audio-source-list
	.list-header(v-if="title")
		.header-title-group
			i.mdi.mdi-translate.header-icon(aria-hidden="true")
			.header-text
				h4 {{ title }}
				p.header-subtitle {{ subtitle || $t('Add multi-language audio or video interpretation channels for attendees.') }}
				p.header-warning(v-if="!translationModelSetup")
					i.mdi.mdi-alert-circle-outline(aria-hidden="true")
					span {{ $t('No translation model configured. Please set up a model first.') }}
		.header-actions
			bunt-button.btn-add-entry(@click="addEntry", :disabled="disabled")
				i.mdi.mdi-plus(aria-hidden="true")
				span {{ $t('Add another language') }}
			a.btn-settings-link(
				v-if="settingsUrl"
				:href="settingsUrl"
				target="_blank"
				rel="noopener noreferrer"
				:aria-label="$t('Manage Interpretation')"
				:title="$t('Manage Interpretation')"
			)
				i.mdi.mdi-cog(aria-hidden="true")

	.empty-state(v-if="entries.length === 0")
		i.mdi.mdi-translate-off(aria-hidden="true")
		p {{ $t('No interpretation channels added yet. Click "Add another language" above to add one.') }}
		bunt-button.btn-add-entry(v-if="!title", :disabled="disabled", @click="addEntry")
			i.mdi.mdi-plus(aria-hidden="true")
			span {{ $t('Add another language') }}

	.entries-container(v-else)
		.language-url-entry(v-for="(entry, index) in entries" :key="index")
			.entry-header
				.entry-badge
					i.mdi.mdi-web(aria-hidden="true")
					span {{ $t('Channel') }} # {{ index + 1 }}
				button.btn-delete-entry(
					type="button"
					:title="$t('Remove Channel')"
					:disabled="disabled"
					@click="removeEntry(index)"
				)
					i.mdi.mdi-trash-can-outline(aria-hidden="true")

			.entry-fields-grid
				.field-group.lang-field
					label.field-label
						| {{ $t('Language') }}
						span.required-star *
					.custom-select-wrapper
						i.mdi.mdi-earth.select-icon(aria-hidden="true")
						select.custom-select(v-model="entry.language", :disabled="disabled", @change="onLanguageChange(entry)")
							option(value="" disabled) {{ $t('Select language') }}
							option(v-for="opt in languageOptions" :key="opt.id" :value="opt.id") {{ opt.label }}
						i.mdi.mdi-chevron-down.dropdown-arrow(aria-hidden="true")

				.field-group.source-field
					label.field-label
						| {{ $t('Audio / Video Source (YouTube, WHEP, or WHIP)') }}
						span.required-star *
					.input-wrapper
						input.text-input(
							type="text"
							v-model="entry.url"
							:placeholder="$t('YouTube URL/ID, WHEP, or WHIP endpoint (e.g. https://youtu.be/... or https://.../whep)')"
							:disabled="disabled"
							@blur="normalizeEntry(entry)"
							@input="syncLegacyField(entry)"
						)
					.source-field-hint(v-if="isVoxbento && entry.language && !entry.url")
						i.mdi.mdi-information-outline(aria-hidden="true")
						span {{ $t('No active VoxBento booth found for this language yet. Save to create the booth in VoxBento and populate its stream URL, or provide a manual stream URL.') }}

			.entry-switch-row
				bunt-switch(
					name="use_video",
					v-model="entry.use_video",
					:disabled="disabled",
					:label="$t('Use audio and captions from this interpretation channel')",
					:hint="$t('If enabled, attendees see both video and audio from this channel. If disabled, attendees hear the audio while watching the main video.')"
				)

		.list-actions-bar(v-if="!title")
			bunt-button.btn-add-entry(:disabled="disabled", @click="addEntry")
				i.mdi.mdi-plus(aria-hidden="true")
				span {{ $t('Add another language') }}
</template>

<script>
import ISO6391 from 'iso-639-1'
import {
	defaultLanguageStreamEntry,
	getWhepUrlForLanguage,
	normalizeLanguageStreamEntry,
} from 'lib/interpretation-language-streams'

export default {
	name: 'LanguageAudioSourceList',
	inject: {
		interpretationAdmin: { default: null },
	},
	props: {
		entries: {
			type: Array,
			required: true,
		},
		title: {
			type: String,
			default: '',
		},
		subtitle: {
			type: String,
			default: '',
		},
		roomId: {
			type: [String, Number],
			default: null,
		},
		settingsUrl: {
			type: String,
			default: null,
		},
		translationModelSetup: {
			type: Boolean,
			default: true,
		},
		fallbackEntries: {
			type: Array,
			default: () => [],
		},
		interpreter: {
			type: String,
			default: '',
		},
		autoPopulateWhep: {
			type: Boolean,
			default: false,
		},
		disabled: {
			type: Boolean,
			default: false,
		},
	},
	data() {
		return {
			languageOptions: [],
		}
	},
	computed: {
		currentInterpreter() {
			return this.interpreter || this.interpretationAdmin?.interpreter || ''
		},
		isVoxbento() {
			return this.autoPopulateWhep || this.currentInterpreter === 'voxbento'
		},
		effectiveFallbackEntries() {
			if (Array.isArray(this.fallbackEntries) && this.fallbackEntries.length > 0) {
				return this.fallbackEntries
			}
			return this.interpretationAdmin?.languageStreams || []
		},
	},
	watch: {
		entries: {
			immediate: true,
			handler(entries) {
				if (!Array.isArray(entries)) return
				for (const entry of entries) {
					normalizeLanguageStreamEntry(entry)
				}
				this.autoPopulateEntries()
			}
		},
		effectiveFallbackEntries: {
			deep: true,
			handler() {
				this.autoPopulateEntries()
			}
		},
		isVoxbento: {
			handler(val) {
				if (val) {
					this.autoPopulateEntries()
				}
			}
		}
	},
	created() {
		this.languageOptions = ISO6391.getAllCodes().map(code => ({
			id: ISO6391.getName(code),
			label: ISO6391.getName(code),
		}))
	},
	mounted() {
		this.autoPopulateEntries()
	},
	methods: {
		addEntry() {
			this.entries.push(defaultLanguageStreamEntry())
		},
		removeEntry(index) {
			this.entries.splice(index, 1)
		},
		normalizeEntry(entry) {
			normalizeLanguageStreamEntry(entry)
		},
		syncLegacyField(entry) {
			entry.youtube_id = entry.url
		},
		onLanguageChange(entry) {
			if (!entry) return
			if (this.isVoxbento && entry.language) {
				const otherFallback = (this.effectiveFallbackEntries || []).filter(e => e !== entry)
				const whepUrl = getWhepUrlForLanguage(entry.language, otherFallback)
				const isAutoPopulated = !entry.url || entry.url.includes('/whep') || entry.is_auto_populated
				if (isAutoPopulated) {
					entry.url = whepUrl || ''
					entry.youtube_id = whepUrl || ''
					entry.is_auto_populated = Boolean(whepUrl)
				}
			}
		},
		autoPopulateEntries() {
			if (!this.isVoxbento || !Array.isArray(this.entries)) return
			const fallback = this.effectiveFallbackEntries
			if (!fallback || fallback.length === 0) return
			for (const entry of this.entries) {
				if (entry.language && !entry.url && !entry.youtube_id) {
					const otherFallback = fallback.filter(e => e !== entry)
					const whepUrl = getWhepUrlForLanguage(entry.language, otherFallback)
					if (whepUrl) {
						entry.url = whepUrl
						entry.youtube_id = whepUrl
						entry.is_auto_populated = true
					}
				}
			}
		}
	},
}
</script>

<style lang="stylus">
.language-audio-source-list
	display: flex
	flex-direction: column
	gap: 16px

	.list-header
		display: flex
		align-items: center
		justify-content: space-between
		flex-wrap: wrap
		gap: 12px
		.header-title-group
			display: flex
			align-items: center
			gap: 10px
			.header-icon
				font-size: 22px
				color: var(--clr-primary)
			.header-text
				h4
					margin: 0
					font-size: 15px
					font-weight: 600
					color: $clr-grey-900
				.header-subtitle
					margin: 2px 0 0 0
					font-size: 13px
					color: $clr-secondary-text-light
				.header-warning
					display: flex
					align-items: center
					gap: 4px
					margin: 4px 0 0 0
					font-size: 13px
					color: $clr-danger
		.header-actions
			display: flex
			align-items: center
			gap: 12px

		.btn-add-entry
			themed-button-secondary()
			font-size: 13px
			font-weight: 500
			border-radius: 6px
			height: 38px
			display: inline-flex
			align-items: center
			gap: 6px

		.btn-settings-link
			display: inline-flex
			align-items: center
			justify-content: center
			width: 38px
			height: 38px
			border-radius: 6px
			background-color: $clr-grey-100
			color: $clr-grey-700
			text-decoration: none
			transition: background-color 0.2s ease, color 0.2s ease
			&:hover
				background-color: $clr-grey-200
				color: var(--clr-primary)
			i
				font-size: 20px

	.empty-state
		display: flex
		flex-direction: column
		align-items: center
		justify-content: center
		padding: 24px
		background-color: $clr-grey-50
		border: 1px dashed $clr-grey-300
		border-radius: 8px
		color: $clr-grey-600
		text-align: center
		gap: 6px
		i
			font-size: 28px
			color: $clr-grey-400
		p
			margin: 0
			font-size: 13px

	.entries-container
		display: flex
		flex-direction: column
		gap: 12px

	.language-url-entry
		display: flex
		flex-direction: column
		gap: 14px
		background-color: $clr-white
		border: 1px solid $clr-grey-300
		border-radius: 8px
		padding: 16px
		position: relative
		transition: border-color 0.15s ease, box-shadow 0.15s ease
		&:hover
			border-color: $clr-grey-400

		.entry-header
			display: flex
			align-items: center
			justify-content: space-between
			padding-bottom: 8px
			border-bottom: 1px solid $clr-grey-100
			.entry-badge
				display: inline-flex
				align-items: center
				gap: 6px
				font-size: 13px
				font-weight: 600
				color: $clr-grey-800
				i
					font-size: 16px
					color: var(--clr-primary)
			.btn-delete-entry
				background: transparent
				border: none
				color: $clr-grey-500
				cursor: pointer
				padding: 4px 8px
				border-radius: 4px
				font-size: 18px
				display: inline-flex
				align-items: center
				justify-content: center
				transition: color 0.15s ease, background-color 0.15s ease
				&:hover
					color: $clr-danger
					background-color: rgba($clr-danger, 0.08)
				&:disabled
					opacity: 0.5
					cursor: not-allowed
					&:hover
						color: $clr-grey-500
						background-color: transparent

		.entry-fields-grid
			display: grid
			grid-template-columns: 200px 1fr
			gap: 16px
			@media (max-width: 640px)
				grid-template-columns: 1fr

		.field-group
			display: flex
			flex-direction: column
			gap: 6px
			.field-label
				font-size: 13px
				font-weight: 500
				color: $clr-grey-700
				.required-star
					color: $clr-danger

		.custom-select-wrapper
			position: relative
			display: flex
			align-items: center
			background: #ffffff
			border: 1px solid $clr-grey-300
			border-radius: 6px
			height: 40px
			box-sizing: border-box
			&:focus-within
				border-color: var(--clr-primary)
				box-shadow: 0 0 0 2px rgba(187, 0, 17, 0.15)
			.select-icon
				display: flex
				align-items: center
				padding-left: 10px
				color: $clr-grey-500
				font-size: 18px
				pointer-events: none
			.custom-select
				width: 100%
				height: 100%
				padding: 0 32px 0 8px
				border: none
				background: transparent
				font-size: 14px
				font-family: inherit
				color: $clr-grey-800
				cursor: pointer
				outline: none
				appearance: none
			.dropdown-arrow
				position: absolute
				right: 10px
				color: $clr-grey-500
				font-size: 20px
				pointer-events: none

		.input-wrapper
			.text-input
				width: 100%
				height: 40px
				padding: 0 12px
				border: 1px solid $clr-grey-300
				border-radius: 6px
				font-size: 14px
				font-family: inherit
				color: $clr-grey-800
				background: #ffffff
				box-sizing: border-box
				outline: none
				transition: border-color 0.15s ease, box-shadow 0.15s ease
				&:focus
					border-color: var(--clr-primary)
					box-shadow: 0 0 0 2px rgba(187, 0, 17, 0.15)

		.source-field-hint
			display: flex
			align-items: center
			gap: 6px
			margin-top: 6px
			font-size: 12px
			line-height: 1.4
			color: $clr-secondary-text-light
			i
				font-size: 16px
				color: var(--clr-primary, #1e88e5)
				flex-shrink: 0

		.entry-switch-row
			margin-top: 4px
			padding-top: 8px
			border-top: 1px solid $clr-grey-100
			.bunt-switch
				margin: 0
</style>
