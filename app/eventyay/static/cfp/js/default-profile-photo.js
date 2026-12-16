for (const form of document.querySelectorAll('.avatar-form')) {
    const checkbox = form.querySelector('input[name$="use_default_profile_photo"]');
    const controls = form.querySelector('[data-event-photo-controls]');
    const preview = form.querySelector('[data-default-photo-preview]');
    if (!checkbox || !controls || !preview) continue;
    const metadata = form.closest('form').querySelectorAll('[data-event-photo-metadata]');

    const update = () => {
        controls.hidden = checkbox.checked;
        controls.disabled = checkbox.checked;
        preview.hidden = !checkbox.checked;
        for (const fieldset of metadata) {
            fieldset.hidden = checkbox.checked;
            fieldset.disabled = checkbox.checked;
        }
    };

    checkbox.addEventListener('change', update);
    update();
}
