document.addEventListener('DOMContentLoaded', function() {
    const checkboxes = document.querySelectorAll('.task-checkbox');
    checkboxes.forEach(checkbox => {
        const form = checkbox.closest('.task-form');
        const committedChecked = checkbox.checked;
        checkbox.addEventListener('change', function() {
            if (!form) {
                return;
            }
            this.disabled = true;
            const restore = () => {
                this.disabled = false;
                this.checked = committedChecked;
            };
            if (typeof form.requestSubmit === 'function') {
                let validationBlocked = false;
                const onInvalid = () => {
                    validationBlocked = true;
                };
                form.addEventListener('unsavedchanges:stay', restore, { once: true });
                form.addEventListener('invalid', onInvalid, true);
                try {
                    form.requestSubmit();
                } catch (err) {
                    form.removeEventListener('invalid', onInvalid, true);
                    form.removeEventListener('unsavedchanges:stay', restore);
                    restore();
                    throw err;
                }
                form.removeEventListener('invalid', onInvalid, true);
                if (
                    validationBlocked ||
                    (!form.noValidate && typeof form.checkValidity === 'function' && !form.checkValidity())
                ) {
                    form.removeEventListener('unsavedchanges:stay', restore);
                    restore();
                }
            } else {
                form.submit();
            }
        });
    });
});
