import '../src/components/AppBar.vue?vue&type=style&index=0&lang.stylus'
import { createApp, h, nextTick, ref } from 'vue'
import AudioTranslationDropdown from '../src/components/AudioTranslationDropdown.vue'
import MenuDropdown from '../src/components/MenuDropdown.vue'

const languages = Array.from({ length: 30 }, (_, index) => ({ language: 'Language ' + index }))
const open = ref(false)
createApp({
	render: () => [
		h(AudioTranslationDropdown, { languages, label: 'Interpretation' }),
		h(MenuDropdown, {
			modelValue: open.value,
			'onUpdate:modelValue': value => { open.value = value },
			strategy: 'fixed'
		}, {
			button: ({ toggle }) => h('button', { id: 'edge', style: 'position:fixed;right:0;top:0', onClick: toggle }, 'Open'),
			menu: () => languages.map(item => h('div', item.language))
		})
	]
}).mount('#app')

const settle = () => new Promise(resolve => setTimeout(resolve, 0))
const toggle = document.querySelector('.language-toggle')
toggle.click()
await settle()
toggle.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowUp' }))
await nextTick()
await settle()
const list = document.querySelector('.language-menu')
const highlight = list.querySelector('.highlight')
const row = highlight.getBoundingClientRect()
const bounds = list.getBoundingClientRect()
if (highlight.textContent !== languages.at(-1).language || row.top < bounds.top || row.bottom > bounds.bottom) {
	throw new Error('ArrowUp did not reveal the last language')
}
toggle.click()
document.querySelector('#edge').click()
await settle()
const menu = document.querySelector('.c-menu-dropdown .menu')
const rect = menu.getBoundingClientRect()
menu.scrollTop = menu.scrollHeight
if (rect.right > innerWidth || rect.left < 0 || rect.bottom > innerHeight || rect.top < 0 || !menu.scrollTop) {
	throw new Error('Video menu is outside the viewport or cannot scroll')
}
// Exercise the AppBar styles without loading the authenticated video store.
const bar = document.createElement('div')
bar.className = 'c-app-bar'
bar.innerHTML = `
	<div class="nav-actions">
		<div class="language-menu">
			<div class="language-dropdown"><button class="language-option"></button></div>
		</div>
		<div class="user-section">
			<div class="user-menu">
				<div class="profile-dropdown"><a class="menu-item"><span class="menu-item-label"></span></a></div>
			</div>
		</div>
	</div>`
document.body.append(bar)
for (const label of bar.querySelectorAll('.language-option, .menu-item-label')) {
	label.textContent = 'Long translated menu item '.repeat(5)
	const box = label.getBoundingClientRect()
	const text = document.createRange()
	text.selectNodeContents(label)
	if (box.left < 0 || box.right > innerWidth || label.scrollWidth > label.clientWidth || text.getClientRects().length < 2) {
		throw new Error(label.className + ' did not wrap inside the viewport')
	}
}
document.body.textContent = 'Video dropdowns passed'
