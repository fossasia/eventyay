import { createApp, defineCustomElement } from 'vue'
import Buntpapier from 'buntpapier'
import App from '~/App.vue'
import { createI18nPlugin } from './i18n.js'

const configureApp = (app) => {
        app.use(Buntpapier)
        app.use(createI18nPlugin())
}

const EventyaySchedule = defineCustomElement(App, {
        configureApp
})

const PretalxSchedule = defineCustomElement(App, {
        configureApp
})

customElements.define('eventyay-schedule', EventyaySchedule)
customElements.define('pretalx-schedule', PretalxSchedule)
