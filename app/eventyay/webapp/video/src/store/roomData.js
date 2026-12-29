import api from 'lib/api'

export function isActiveRoom(state, roomId) {
	return roomId != null && state.activeRoom != null && String(state.activeRoom.id) === String(roomId)
}

export function roomListAction(type, key) {
	return async ({state, rootState}, room) => {
		if (!isActiveRoom(rootState, room?.id) || !room.modules?.some(module => module.type === type)) return
		const visit = rootState.roomVisit
		let items
		try {
			items = await api.call(`${type}.list`, {room: room.id})
		} catch (error) {
			if (visit !== rootState.roomVisit) return
			console.warn(`Failed to load ${key} for room`, room.id, error?.apiError?.code ?? error?.name)
			items = []
		}
		if (visit === rootState.roomVisit) state[key] = items
	}
}
