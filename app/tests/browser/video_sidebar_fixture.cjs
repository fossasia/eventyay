// Run from webapp/video with its normal npm dependencies. Mount only the
// navigation controls, without starting the room, chat or streaming services.
const {readFileSync} = require('node:fs')
const {createRequire} = require('node:module')
const local = createRequire(process.cwd() + '/package.json')
const pug = local('pug')
const stylus = local('stylus')
const read = path => readFileSync('src/' + path, 'utf8')
const app = read('App.vue')
const sidebar = read('components/OrganiserSidebar.vue')
const bar = read('components/AppBar.vue')

function style(source) {
    const [, sheet] = source.match(/<style lang="stylus">([\s\S]*?)<\/style>/)
    return stylus.render(sheet, {imports: ['./src/styles/media-queries.styl']})
}

// Keep the production event bindings, component props and mobile class.
const button = bar.match(/button\.navbar-toggle-sidebar[\s\S]*?\n\s*\)/)[0]
const drawer = sidebar.match(/aside\.c-organiser-sidebar[\s\S]*?\n\)/)[0]
const appBar = app.match(/app-bar\(.*@toggle-sidebar.*\)/)[0]
const backdrop = app.match(/\.sidebar-backdrop\(v-if=.*\)/)[0]
const organiser = app.match(/organiser-sidebar\(v-if=.*\)/)[0]
const toggle = app.match(/toggleSidebar\(\) \{[\s\S]*?\n\t\t\}/)[0]
const state = read('lib/sidebarState.js').replaceAll('export function', 'function')
const template = pug.render([appBar, backdrop, organiser].join('\n'))
const mount = `
    ${state}
    const app = Vue.createApp({
        template: ${JSON.stringify(template)},
        components: {
            AppBar: {
                props: ['showActions'],
                template: ${JSON.stringify(pug.render(button, {doctype: 'html'}))},
                data: () => ({toggleNavigationLabel: 'Menu'})
            },
            OrganiserSidebar: {
                props: ['collapsed', 'showMobile'],
                template: ${JSON.stringify(pug.render(drawer, {doctype: 'html'}))},
                data: () => ({snapBack: false, sidebarStyle: null})
            }
        },
        data: () => ({isAdminRoute: true, showMobileSidebar: false,
            sidebarArea: getSidebarArea(true), savedSidebarCollapsed: loadSavedSidebarState()}),
        computed: {
            sidebarCollapsed() {
                return resolveSidebarCollapsed(this.sidebarArea, this.savedSidebarCollapsed[this.sidebarArea])
            }
        },
        methods: {${toggle}}
    })
    app.config.globalProperties.$t = text => text
    app.config.globalProperties.$mq = {below: {m: matchMedia('(max-width: 992px)').matches}}
    app.mount('.v-app')
`
console.log(JSON.stringify({vue: local.resolve('vue/dist/vue.global.prod.js'), css: style(app) + style(sidebar), mount}))
