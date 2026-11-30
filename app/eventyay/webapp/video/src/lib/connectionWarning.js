// How long the connection has to stay down before we tell the user.
// Page loads, navigation and short network blips usually reconnect well within this.
export const CONNECTION_WARNING_DELAY = 10000

/**
 * Calls onChange(true) once the connection has been down for `delay` ms,
 * and onChange(false) as soon as it is back.
 */
export function createConnectionWarning(onChange, delay = CONNECTION_WARNING_DELAY) {
	let timer = null
	const cancel = () => {
		clearTimeout(timer)
		timer = null
	}
	return {
		update(connected) {
			cancel()
			if (connected) {
				onChange(false)
				return
			}
			timer = setTimeout(() => {
				timer = null
				onChange(true)
			}, delay)
		},
		cancel
	}
}
