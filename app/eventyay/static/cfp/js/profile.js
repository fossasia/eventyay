const minSide = 600
const maxPixels = 40000000

// Read container headers, not the file extension or browser-supplied MIME type.
function checkFormat(buffer, messages) {
    const bytes = new Uint8Array(buffer)
    const view = new DataView(buffer)
    function checkDimensions(width, height) {
        if (!width || !height) return messages.invalid
        if (width * height > maxPixels) return messages.tooManyPixels
    }
    const tag = offset => String.fromCharCode(...bytes.subarray(offset, offset + 4))
    if (bytes[0] === 0xff && bytes[1] === 0xd8 && bytes[2] === 0xff) {
        // Browsers can decode partial JPEGs even when the end marker is missing.
        let end = bytes.lastIndexOf(0xd9)
        while (end > 0 && bytes[end - 1] !== 0xff) end = bytes.lastIndexOf(0xd9, end - 1)
        if (end < 1) return messages.invalid
        // Skip metadata segments until the start-of-frame marker.
        let offset = 2
        while (offset < end && bytes[offset] === 0xff) {
            while (bytes[offset] === 0xff) offset++
            const marker = bytes[offset++]
            if (marker === 0xda || offset + 2 > end) break
            const length = view.getUint16(offset)
            if (length < 2 || offset + length > end) break
            if (marker >= 0xc0 && marker <= 0xcf && ![0xc4, 0xc8, 0xcc].includes(marker)) {
                if (length < 8) return messages.invalid
                return checkDimensions(view.getUint16(offset + 5), view.getUint16(offset + 3))
            }
            offset += length
        }
        return messages.invalid
    }
    if (tag(0) === '\x89PNG') {
        if (bytes.length < 33 || tag(12) !== 'IHDR') return messages.invalid
        const problem = checkDimensions(view.getUint32(16), view.getUint32(20))
        if (problem) return problem
        for (let i = 8; i + 12 <= bytes.length; i += view.getUint32(i) + 12) {
            if (tag(i + 4) === 'acTL') return messages.animated
            if (tag(i + 4) === 'IEND') return
        }
        return messages.invalid
    }
    if (tag(0) === 'RIFF' && tag(8) === 'WEBP') {
        if (view.getUint32(4, true) + 8 > bytes.length) return messages.invalid
        // Extended WebP has a canvas header in addition to the encoded frame.
        for (let i = 12; i + 8 <= bytes.length;) {
            const size = view.getUint32(i + 4, true)
            const data = i + 8
            if (data + size > bytes.length) return messages.invalid
            if (tag(i) === 'VP8X' && size === 10) {
                if (bytes[data] & 2) return messages.animated
                const uint24 = pos => view.getUint16(pos, true) + bytes[pos + 2] * 65536
                const problem = checkDimensions(uint24(data + 4) + 1, uint24(data + 7) + 1)
                if (problem) return problem
            } else if (tag(i) === 'VP8 ' && size >= 10) {
                return checkDimensions(view.getUint16(data + 6, true) & 0x3fff, view.getUint16(data + 8, true) & 0x3fff)
            } else if (tag(i) === 'VP8L' && size >= 5) {
                const bits = view.getUint32(data + 1, true)
                return checkDimensions((bits & 0x3fff) + 1, ((bits >>> 14) & 0x3fff) + 1)
            }
            i = data + size + (size % 2)
        }
        return messages.invalid
    }
    return messages.unsupported
}

function readPhoto(file) {
    return new Promise((resolve, reject) => {
        const reader = new FileReader()
        reader.onload = () => resolve(reader.result)
        reader.onerror = () => reject(reader.error)
        reader.readAsDataURL(file)
    })
}

function initSpeakerPhoto(form) {
    const input = form.querySelector('.eventyay-image-file')
    const container = input.closest('.eventyay-image-input')
    const current = container.querySelector('.eventyay-image-current')
    const picker = container.querySelector('.eventyay-image-picker')
    const clear = container.querySelector('.eventyay-image-clear')
    const preview = form.querySelector('[data-event-photo-controls] .form-image-preview')
    const coordinates = form.querySelector('[data-photo-crop]')
    const error = form.querySelector('[data-photo-error]')
    const dialog = form.querySelector('.speaker-crop')
    const stage = dialog.querySelector('.speaker-crop-stage')
    const image = stage.querySelector('img')
    const zoom = dialog.querySelector('input')
    const apply = dialog.querySelector('[data-apply]')
    const dimensions = dialog.querySelector('.speaker-crop-size')
    let cropper
    let confirmed = input.files
    let selection = 0

    container.querySelector('.eventyay-image-replace')?.addEventListener('click', () => input.click())
    picker.addEventListener('click', event => {
        if (event.target.tagName !== 'LABEL') input.click()
    })
    container.querySelector('.eventyay-image-delete')?.addEventListener('click', () => {
        selection++
        clear.checked = true
        input.value = ''
        confirmed = input.files
        coordinates.value = ''
        error.textContent = ''
        preview.classList.add('d-none')
        current.hidden = true
        picker.hidden = false
        container.classList.remove('has-image')
        picker.querySelector('.eventyay-file-name').textContent = ''
    })

    function startCrop(files) {
        const {naturalWidth: width, naturalHeight: height} = image
        stage.style.setProperty('--photo-ratio', width / height)
        apply.disabled = true
        dialog.showModal()

        let correctingSize = false
        const fitRatio = () => Math.min(stage.clientWidth / width, stage.clientHeight / height)
        cropper = new Cropper(image, {
            aspectRatio: 1,
            viewMode: 1,
            minContainerWidth: 0,
            minContainerHeight: 0,
            autoCropArea: 1,
            dragMode: 'move',
            toggleDragModeOnDblclick: false,
            checkOrientation: false, // Native image decoding already applies EXIF orientation.
            preview: dialog.querySelector('.speaker-crop-preview'),
            crop(event) {
                const size = Math.round(event.detail.width)
                // Cropper reports the selection in original pixels, even after zoom or resize.
                apply.disabled = size < minSide
                if (apply.disabled && !correctingSize) {
                    // setData emits another crop event synchronously.
                    correctingSize = true
                    cropper.setData({width: minSide, height: minSide})
                    correctingSize = false
                    return
                }
                dimensions.textContent = `${size} \u00d7 ${size} px`
                const scale = cropper.getCropBoxData().width / fitRatio()
                zoom.max = Math.max(1, scale / minSide)
                zoom.value = scale / event.detail.width
                zoom.disabled = Math.round(scale) <= minSide
            },
            zoom(event) {
                const max = cropper.getCropBoxData().width / minSide
                if (event.detail.ratio > max + 1e-6 || event.detail.ratio < fitRatio() - 1e-6) {
                    event.preventDefault()
                }
            },
        })
        zoom.oninput = () => {
            const box = cropper.getCropBoxData()
            cropper.zoomTo(zoom.valueAsNumber * fitRatio(), {
                x: box.left + box.width / 2,
                y: box.top + box.height / 2,
            })
        }
        apply.onclick = () => {
            const data = cropper.getData()
            const size = Math.round(data.width)
            if (size < minSide) return
            coordinates.value = JSON.stringify({
                x: Math.max(0, Math.min(Math.round(data.x), width - size)),
                y: Math.max(0, Math.min(Math.round(data.y), height - size)),
                width: size,
                height: size,
            })
            confirmed = files
            input.files = files
            if (clear) clear.checked = false
            const name = current && !current.hidden
                ? current.querySelector('.eventyay-image-name')
                : picker.querySelector('.eventyay-file-name')
            name.textContent = name.title = files[0].name
            const url = cropper.getCroppedCanvas({width: 240, height: 240}).toDataURL()
            const link = preview.querySelector('a')
            link.href = url
            link.dataset.lightbox = url
            preview.querySelector('img').src = url
            preview.classList.remove('d-none')
            dialog.close()
        }
    }

    stage.addEventListener('keydown', event => {
        const moves = {ArrowLeft: [-5, 0], ArrowRight: [5, 0], ArrowUp: [0, -5], ArrowDown: [0, 5]}
        if (moves[event.key]) {
            event.preventDefault()
            const box = cropper.getCropBoxData()
            const [dx, dy] = moves[event.key]
            cropper.setCropBoxData({left: box.left + dx, top: box.top + dy})
            // Pan the zoomed image once the selection reaches the viewport edge.
            const moved = cropper.getCropBoxData()
            const panX = moved.left - box.left - dx
            const panY = moved.top - box.top - dy
            if (panX || panY) cropper.move(panX, panY)
        }
    })
    for (const cancel of dialog.querySelectorAll('[data-cancel]')) {
        cancel.addEventListener('click', () => dialog.close())
    }
    dialog.addEventListener('close', () => {
        cropper.destroy()
        cropper = null
        apply.onclick = null
        zoom.oninput = null
        image.removeAttribute('src')
    })

    input.addEventListener('change', async () => {
        const files = input.files
        // Only Apply Crop commits the selection. Cancel (including Escape),
        // validation failures and submissions during decoding keep the previous file.
        input.files = confirmed
        const file = files[0]
        if (!file) return
        const id = ++selection
        const messages = error.dataset
        error.textContent = ''
        if (file.size > 10 * 1024 * 1024) {
            error.textContent = messages.tooLarge
            return
        }
        try {
            const problem = checkFormat(await file.arrayBuffer(), messages)
            if (id !== selection) return
            if (problem) {
                error.textContent = problem
                return
            }
            const src = await readPhoto(file)
            if (id !== selection) return
            image.src = src
            await image.decode()
            if (id !== selection) return
            const {naturalWidth: width, naturalHeight: height} = image
            if (width * height > maxPixels) error.textContent = messages.tooManyPixels
            else if (Math.min(width, height) < minSide) {
                error.textContent = messages.tooSmall.replace('%(width)d', width).replace('%(height)d', height)
            } else startCrop(files)
        } catch (err) {
            if (id !== selection) return
            console.error('Could not load speaker photo', err)
            error.textContent = messages.invalid
        }
    })
}

document.querySelectorAll('.avatar-form').forEach(initSpeakerPhoto)
