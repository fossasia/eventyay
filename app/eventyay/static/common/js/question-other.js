document.addEventListener('click', event => {
    const button = event.target.closest('[data-clear-other-choice]');
    if (!button) return;

    const group = button.closest('[data-other-choice-group]');
    const selected = group.querySelector('input[type="radio"]:checked');
    if (!selected) return;

    selected.checked = false;
    group.querySelector('.other-choice-text input').value = '';
    selected.focus();
    selected.dispatchEvent(new Event('change', { bubbles: true }));
});
