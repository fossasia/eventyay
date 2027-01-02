function initImageCropper() {
    var cropper = null;
    var currentInput = null;

    var image = document.getElementById('cropperImage');

    var cropApplied = false;

    var config = {
        'id_settings-event_logo_image': { ratio: NaN }, // Free form aspect ratio for Logo
        'id_settings-logo_image': { ratio: 1920 / 640 }, // 3:1 aspect ratio for Header Image (recommended 1920x640)
        'id_basics-logo_image': { ratio: 1920 / 640 }, // 3:1 aspect ratio for Meetup Creation Header Image (recommended 1920x640)
        'id_settings-event_preview_image': { ratio: 16 / 9 }, // 16:9 aspect ratio for Event Preview Image (recommended 16:9)
        'id_settings-organizer_logo_image': { ratio: NaN }, // Free form aspect ratio for Organizer Logo
        'id_settings-organizer_header_image': { ratio: 1920 / 640 }, // Aspect ratio for Organizer Header Image (recommended 1920x640)
        'id_settings-og_image': { ratio: 1200 / 630 }, // 1200:630 aspect ratio for Social Media Image (recommended 1200x630)
        'id_picture': { ratio: NaN }, // Free form aspect ratio for Product picture
        'id_profile_picture': { ratio: 1 } // 1:1 aspect ratio for Profile Picture
    };

    function initCropperForInput(inputId) {
        const input = document.getElementById(inputId);
        if (!input) return;

        // Insert hidden fields right after the input
        const hiddenFields = document.createDocumentFragment();
        for (const suffix of ['x', 'y', 'w', 'h']) {
            const field = document.createElement('input');
            field.type = 'hidden';
            field.name = `${input.name}_crop_${suffix}`;
            field.id = `id_${field.name}`;
            hiddenFields.appendChild(field);
        }
        input.after(hiddenFields);

        const clearValue = function() {
            input.value = '';
        };
        input.addEventListener('mousedown', clearValue);
        input.addEventListener('click', clearValue);

        input.addEventListener('change', function(e) {
            var files = e.target.files;
            if (files && files.length > 0) {
                var file = files[0];
                if (!file.type.startsWith('image/')) return;
                
                // Bypass cropper for GIFs to preserve animations (backend skips optimization for animated GIFs anyway)
                if (file.type === 'image/gif') {
                    return;
                }
                
                cropApplied = false;
                currentInput = inputId;
                const selection = startSelection();
                var reader = new FileReader();
                reader.onload = function(evt) {
                    if (selection !== activeSelection) return;
                    image.src = evt.target.result;

                    var setupCropper = function() {
                        if (selection !== activeSelection) return;
                        waitForImage(selection, function() {
                            fitDialogToImage();
                            window.addEventListener('resize', fitDialogToImage);
                            cropper = new Cropper(image, {
                                aspectRatio: config[inputId].ratio,
                                viewMode: 1,
                                ready: function() {
                                    if (selection === activeSelection) saveBtn.disabled = false;
                                },
                            });
                        });
                    };

                    showModal(setupCropper);
                };
                reader.onerror = function() {
                    if (selection !== activeSelection) return;
                    console.error('image_cropper: could not read the selected file', file.name, reader.error);
                    showModal(function() {
                        if (selection === activeSelection) showLoadError();
                    });
                };
                reader.readAsDataURL(file);
            }
        });
    }

    const modalEl = document.getElementById('cropperModal');
    const saveBtn = document.getElementById('cropperSaveBtn');
    if (!modalEl || !saveBtn) return;
    // Bootstrap 3's modal is a jQuery plugin: it can only be opened and closed
    // through $.fn.modal, and its events are triggered through jQuery, so
    // addEventListener cannot observe them. jQuery is used for that only.
    const bootstrapModal = window.jQuery(modalEl);
    const dialogEl = modalEl.querySelector('.modal-dialog');
    const contentEl = modalEl.querySelector('.modal-content');
    const imageArea = modalEl.querySelector('.img-container');

    // Each file selection gets a new id. Asynchronous callbacks (file reading,
    // image decoding) of an older selection, or of a closed modal, compare their
    // id with activeSelection and do nothing when they are stale.
    let activeSelection = 0;
    let removeImageListeners = null;
    let loadErrorEl = null;

    function startSelection() {
        resetLoadState();
        saveBtn.disabled = true;
        activeSelection += 1;
        return activeSelection;
    }

    // Undoes everything a selection may have set up; used before a new
    // selection starts and when the modal closes.
    function resetLoadState() {
        activeSelection += 1;
        if (removeImageListeners) removeImageListeners();
        window.removeEventListener('resize', fitDialogToImage);
        if (cropper) {
            cropper.destroy();
            cropper = null;
        }
        if (loadErrorEl) loadErrorEl.hidden = true;
        resetDialogSize();
    }

    function showModal(onShown) {
        if (modalEl.getClientRects().length > 0) {
            onShown();
        } else {
            bootstrapModal.one('shown.bs.modal', onShown);
            document.body.classList.add('cropper-open');
            bootstrapModal.modal({ backdrop: 'static', keyboard: false, show: false });
            // Bootstrap 3's adjustDialog() writes asymmetric inline paddingLeft/paddingRight
            // for scrollbars, which pushes the viewport-bounded cropper dialog off-center.
            const modalInstance = bootstrapModal.data('bs.modal');
            if (modalInstance && typeof modalInstance.adjustDialog === 'function') {
                modalInstance.adjustDialog = function() {};
            }
            bootstrapModal.modal('show');
        }
    }

    function waitForImage(selection, onLoaded) {
        if (image.complete) {
            if (image.naturalWidth) onLoaded();
            else showLoadError();
            return;
        }
        const handleLoad = function() {
            removeImageListeners();
            if (selection === activeSelection) onLoaded();
        };
        const handleError = function() {
            removeImageListeners();
            if (selection === activeSelection) showLoadError();
        };
        image.addEventListener('load', handleLoad);
        image.addEventListener('error', handleError);
        removeImageListeners = function() {
            image.removeEventListener('load', handleLoad);
            image.removeEventListener('error', handleError);
            removeImageListeners = null;
        };
    }

    function showLoadError() {
        console.error('image_cropper: the selected file could not be loaded as an image');
        saveBtn.disabled = true;
        if (!loadErrorEl) {
            const message = 'This image could not be loaded. Please choose a different file.';
            loadErrorEl = document.createElement('p');
            loadErrorEl.className = 'alert alert-danger';
            loadErrorEl.setAttribute('role', 'alert');
            loadErrorEl.textContent = typeof window.gettext === 'function'
                ? window.gettext('This image could not be loaded. Please choose a different file.')
                : message;
            imageArea.before(loadErrorEl);
        }
        loadErrorEl.hidden = false;
    }

    // The image area has a fixed, viewport-bounded size (settings.css). Cap the
    // dialog's width (portrait images) or height (landscape images) at the image's
    // aspect ratio so no empty space is left around it. Only max-width/max-height
    // are set, so the viewport-relative CSS sizes still win when the viewport
    // shrinks; the fit is also recomputed on resize while the cropper is open.
    const MIN_IMAGE_AREA_WIDTH = 320;
    const MIN_IMAGE_AREA_HEIGHT = 120;
    function resetDialogSize() {
        dialogEl.style.maxWidth = '';
        contentEl.style.maxHeight = '';
    }
    function fitDialogToImage() {
        resetDialogSize();
        const areaWidth = imageArea.clientWidth;
        const areaHeight = imageArea.clientHeight;
        if (!areaWidth || !areaHeight || !image.naturalWidth || !image.naturalHeight) return;
        const imageRatio = image.naturalWidth / image.naturalHeight;
        if (imageRatio < areaWidth / areaHeight) {
            const targetWidth = Math.max(Math.round(areaHeight * imageRatio), MIN_IMAGE_AREA_WIDTH);
            if (targetWidth < areaWidth) {
                const dialogWidth = dialogEl.getBoundingClientRect().width - (areaWidth - targetWidth);
                dialogEl.style.maxWidth = `min(${Math.round(dialogWidth)}px, 100%)`;
            }
        } else {
            const targetHeight = Math.max(Math.round(areaWidth / imageRatio), MIN_IMAGE_AREA_HEIGHT);
            if (targetHeight < areaHeight) {
                const contentHeight = contentEl.getBoundingClientRect().height - (areaHeight - targetHeight);
                contentEl.style.maxHeight = `${Math.round(contentHeight)}px`;
            }
        }
    }

    Object.keys(config).forEach(initCropperForInput);

    // Closing while the modal is still fading in makes Bootstrap fire the queued
    // shown.bs.modal afterwards, so pending setups are cancelled when closing starts.
    bootstrapModal.on('hide.bs.modal', function() {
        activeSelection += 1;
        if (removeImageListeners) removeImageListeners();
    });

    bootstrapModal.on('hidden.bs.modal', function() {
        document.body.classList.remove('cropper-open');
        resetLoadState();
        saveBtn.disabled = false;
        if (!cropApplied && currentInput) {
            // If the user cancelled, clear the file input so the uncropped image isn't saved.
            document.getElementById(currentInput).value = '';
        }
        currentInput = null;
    });

    saveBtn.addEventListener('click', function() {
        if (cropper && currentInput) {
            cropApplied = true;
            var cropData = cropper.getData(true);
            const input = document.getElementById(currentInput);
            const fieldName = input.name;
            for (const [suffix, value] of Object.entries({
                x: cropData.x, y: cropData.y, w: cropData.width, h: cropData.height
            })) {
                document.getElementById(`id_${fieldName}_crop_${suffix}`).value = value;
            }

            // Persist the preview directly into the form's existing thumbnail
            var canvas = cropper.getCroppedCanvas();
            if (canvas) {
                var dataUrl = canvas.toDataURL();
                const container = input.closest('[class*="col-"]') || input.parentElement;

                var imgStyles = {
                    maxWidth: '100%',
                    maxHeight: '150px',
                    width: 'auto',
                    objectFit: 'contain',
                    display: 'block',
                    marginBottom: '10px'
                };

                const existingImg = container.querySelector('img');
                if (existingImg) {
                    existingImg.setAttribute('src', dataUrl);
                    Object.assign(existingImg.style, imgStyles);
                    existingImg.removeAttribute('srcset');
                    if (existingImg.parentElement.tagName === 'A') {
                        existingImg.parentElement.setAttribute('href', dataUrl);
                    }

                    const wrapper = existingImg.closest('.initial-file-container');
                    if (wrapper) {
                        wrapper.querySelectorAll('.thumbnailed-file-checkbox').forEach(function(checkbox) {
                            checkbox.checked = false;
                        });
                        wrapper.querySelectorAll('.delete-confirm-msg').forEach(function(msg) {
                            msg.style.display = 'none';
                        });

                        wrapper.querySelectorAll('.btn-delete-image-ajax').forEach(function(delBtn) {
                            delBtn.disabled = false;
                            delBtn.classList.remove('btn-warning');
                            delBtn.classList.add('btn-danger');
                            delBtn.querySelectorAll('i').forEach(function(icon) {
                                icon.classList.remove('fa-spinner', 'fa-spin');
                                icon.classList.add('fa-trash');
                            });
                            delBtn.setAttribute('title', delBtn.getAttribute('data-original-title') || 'Delete Image');
                            delBtn.removeAttribute('data-confirming');
                        });

                        wrapper.classList.remove('thumbnailed-file-initial-hidden');
                        wrapper.style.display = '';
                    }
                } else {
                    const newImg = document.createElement('img');
                    newImg.setAttribute('src', dataUrl);
                    Object.assign(newImg.style, imgStyles);
                    input.before(newImg);
                }
            }

            bootstrapModal.modal('hide');
        }
    });
}

if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initImageCropper);
} else {
    initImageCropper();
}
