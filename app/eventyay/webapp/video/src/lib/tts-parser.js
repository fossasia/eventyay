export async function parseTtsFrame(data) {
	const buffer = data instanceof Blob ? await data.arrayBuffer() : data
	if (!(buffer instanceof ArrayBuffer) || buffer.byteLength < 5) {
		throw new TypeError('Invalid TTS audio frame')
	}

	const view = new DataView(buffer)
	const version = view.getUint8(0)
	const headerLength = view.getUint32(1, false)
	const audioOffset = 5 + headerLength
	if (audioOffset > buffer.byteLength) {
		throw new RangeError('TTS audio frame header exceeds frame length')
	}

	let header
	try {
		header = JSON.parse(new TextDecoder().decode(new Uint8Array(buffer, 5, headerLength)))
	} catch (error) {
		throw new SyntaxError(`Invalid TTS audio frame header: ${error.message}`)
	}

	return {
		version,
		header,
		audio: buffer.slice(audioOffset),
	}
}
