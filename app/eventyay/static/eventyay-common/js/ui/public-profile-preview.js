const initPublicProfilePreview = () => {
    const form = document.querySelector('.public-profile-form');
    if (!form) {
        return;
    }

    const nameInput = form.querySelector('#id_display_name');
    const previewName = form.querySelector('[data-public-profile-preview-name]');
    if (!nameInput || !previewName) {
        return;
    }

    const fallbackName = previewName.dataset.fallbackName || '';
    const updatePreview = () => {
        const trimmed = nameInput.value.trim();
        previewName.textContent = trimmed || fallbackName;
    };

    nameInput.addEventListener('input', updatePreview);
    nameInput.addEventListener('change', updatePreview);
    form.querySelectorAll('input[name="visibility"]').forEach((radio) => {
        radio.addEventListener('change', updatePreview);
    });
    updatePreview();
};

if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initPublicProfilePreview);
} else {
    initPublicProfilePreview();
}
