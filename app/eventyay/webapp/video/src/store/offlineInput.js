export default {
	namespaced: true,
	state: {
		pendingRun: null,
	},
	mutations: {
		setPending(state, run) {
			state.pendingRun = run
		},
		clear(state) {
			state.pendingRun = null
		},
	},
	actions: {
		async attempt({ state, rootState, commit }, run) {
			if (rootState.connected) {
				await run()
				return true
			}
			if (state.pendingRun) return false
			commit('setPending', run)
			return false
		},
		async retry({ state, commit, dispatch }) {
			const { default: rootStore } = await import('./index')
			if (!rootStore.state.connected) {
				dispatch('reconnect', null, { root: true })
				return false
			}
			const run = state.pendingRun
			if (!run) return true
			commit('clear')
			try {
				await run()
				return true
			} catch (error) {
				console.error('Failed to resend offline input', error)
				if (!state.pendingRun) commit('setPending', run)
				return false
			}
		},
		async flush({ state, rootState, commit }) {
			if (!rootState.connected || !state.pendingRun) return
			const run = state.pendingRun
			commit('clear')
			try {
				await run()
			} catch (error) {
				console.error('Failed to resend offline input', error)
				if (!state.pendingRun) commit('setPending', run)
			}
		},
		dismiss({ commit }) {
			commit('clear')
		},
	},
}