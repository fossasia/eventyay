import i18next from 'i18next'

export function getLocalizedString(string: string | Record<string, string>): string {
    if (typeof string === 'string') return string;
    return string[i18next.language] || Object.values(string)[0] || "";
}

export function warningTooltipText(warnings?: { message?: string }[]): string {
    return (warnings ?? []).map((warning) => warning.message).filter((message): message is string => Boolean(message)).join('\n');
}

export function findRoomIndex(room: unknown, rooms: readonly unknown[]): number {
    if (room == null || !Array.isArray(rooms)) return -1;
    const direct = rooms.indexOf(room);
    if (direct > -1) return direct;
    const roomId = typeof room === 'object' ? (room as { id?: unknown }).id : room;
    if (roomId == null) return -1;
    return rooms.findIndex((candidate) => {
        const candId = typeof candidate === 'object' && candidate !== null ? (candidate as { id?: unknown }).id : candidate;
        return candId != null && String(candId) === String(roomId);
    });
}
