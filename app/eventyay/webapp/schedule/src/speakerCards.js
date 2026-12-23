export function chunkIntoRows (items, columnCount) {
	if (!Array.isArray(items) || !items.length) return []
	const normalizedCount = Number.isFinite(columnCount) && columnCount > 0 ? Math.floor(columnCount) : 1
	const rows = []
	for (let index = 0; index < items.length; index += normalizedCount) {
		rows.push(items.slice(index, index + normalizedCount))
	}
	return rows
}
