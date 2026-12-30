/**
 * Tracks whether a pointer interaction both started and ended directly on a
 * dialog backdrop so dragging in either direction (inside -> backdrop or
 * backdrop -> inside) does not trigger backdrop dismissal on the resulting
 * click event.
 */
export function createDialogBackdropTracker () {
	let startedOnBackdrop = false
	let endedOnBackdrop = false

	return {
		onPointerDown (event, dialogEl) {
			const isPrimaryButton = event?.button == null || event.button === 0
			startedOnBackdrop = Boolean(isPrimaryButton && dialogEl && event?.target === dialogEl)
			endedOnBackdrop = false
		},
		onPointerUp (event, dialogEl) {
			const isPrimaryButton = event?.button == null || event.button === 0
			endedOnBackdrop = Boolean(
				startedOnBackdrop &&
				isPrimaryButton &&
				dialogEl &&
				event?.target === dialogEl,
			)
		},
		onPointerCancel () {
			startedOnBackdrop = false
			endedOnBackdrop = false
		},
		shouldCloseOnClick (event, dialogEl) {
			const shouldClose = Boolean(
				startedOnBackdrop &&
				endedOnBackdrop &&
				dialogEl &&
				event?.target === dialogEl,
			)
			startedOnBackdrop = false
			endedOnBackdrop = false
			return shouldClose
		},
		reset () {
			startedOnBackdrop = false
			endedOnBackdrop = false
		},
	}
}
