import { defineConfig } from 'vitest/config'
import vue from '@vitejs/plugin-vue'
import path from 'node:path'

const dirname = import.meta.dirname

// Minimal config for component unit tests. Deliberately separate from vite.config.js
// (no PWA/eslint/stylus plugins); <style> blocks are not processed in tests.
export default defineConfig({
	plugins: [vue()],
	resolve: {
		extensions: ['.js', '.json', '.vue'],
		alias: [
			{ find: 'components', replacement: path.resolve(dirname, 'src/components') },
			{ find: 'lib', replacement: path.resolve(dirname, 'src/lib') },
			{ find: 'theme', replacement: path.resolve(dirname, 'src/theme') }
		]
	},
	test: {
		environment: 'jsdom',
		include: ['src/**/*.spec.js']
	}
})
