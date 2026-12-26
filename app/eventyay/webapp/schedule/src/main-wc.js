import { createApp, defineCustomElement } from 'vue'
import Buntpapier from 'buntpapier'
import App from '~/App.vue'
import { createI18nPlugin } from './i18n.js'

const configureApp = (app) => {
	app.use(Buntpapier)
	app.use(createI18nPlugin())
}

for (const tag of ['eventyay-schedule', 'pretalx-schedule']) {
	if (!customElements.get(tag)) {
		customElements.define(tag, defineCustomElement(App, { configureApp }))
	}
}
