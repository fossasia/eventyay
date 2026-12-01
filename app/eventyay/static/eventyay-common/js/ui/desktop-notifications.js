const permissionStatus = document.getElementById('desktop-notification-permission');
const permissionButton = document.getElementById('request-desktop-notification-permission');

function renderPermission(permission) {
	const statusText = {
		granted: permissionStatus.dataset.granted,
		denied: permissionStatus.dataset.denied,
		default: permissionStatus.dataset.default,
		unsupported: permissionStatus.dataset.unsupported,
	};
	permissionStatus.textContent = statusText[permission] || statusText.unsupported;
	permissionButton.hidden = permission !== 'default';
}

if (!permissionStatus || !permissionButton) {
	console.error('Desktop notification permission controls are missing from the account page.');
} else if (typeof Notification === 'undefined') {
	renderPermission('unsupported');
} else {
	const refreshPermission = () => renderPermission(Notification.permission);
	refreshPermission();
	document.addEventListener('visibilitychange', () => {
		if (!document.hidden) refreshPermission();
	});
	permissionButton.addEventListener('click', async () => {
		permissionButton.disabled = true;
		try {
			const permission = Notification.requestPermission.length
				? await new Promise((resolve) => Notification.requestPermission(resolve))
				: await Notification.requestPermission();
			renderPermission(permission);
		} catch (error) {
			permissionStatus.textContent = permissionStatus.dataset.error;
			console.error('Could not request desktop notification permission.', error);
		} finally {
			permissionButton.disabled = false;
		}
	});
}
