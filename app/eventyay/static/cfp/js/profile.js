const minSide = 600

// Read container headers, not the file extension or browser-supplied MIME type.
function checkFormat(buffer, messages) {
    const bytes = new Uint8Array(buffer)
    const view = new DataView(buffer)
    const tag = offset => String.fromCharCode(...bytes.subarray(offset, offset + 4))
    if (bytes[0] === 0xff && bytes[1] === 0xd8 && bytes[2] === 0xff) {
        // Browsers can decode partial JPEGs even when the end marker is missing.
        let end = bytes.lastIndexOf(0xd9)
        while (end > 0 && bytes[end - 1] !== 0xff) end = bytes.lastIndexOf(0xd9, end - 1)
        if (end < 1) return messages.invalid
        return
    }
    if (tag(0) === '\x89PNG') {
        for (let i = 8; i + 12 <= bytes.length; i += view.getUint32(i) + 12) {
            if (tag(i + 4) === 'acTL') return messages.animated
            if (tag(i + 4) === 'IEND') return
        }
        return messages.invalid
    }
    if (tag(0) === 'RIFF' && tag(8) === 'WEBP') {
        if (view.getUint32(4, true) + 8 > bytes.length) return messages.invalid
        if (tag(12) === 'VP8X' && (bytes[20] & 2)) return messages.animated
        return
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
            if (width * height > 40000000) error.textContent = messages.tooManyPixels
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
