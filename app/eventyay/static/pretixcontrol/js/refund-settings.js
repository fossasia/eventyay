document.getElementById('select-all-refund-methods')?.addEventListener('click', () => {
    document.querySelectorAll('input[name="refund_methods"]').forEach((input) => {
        input.checked = true;
    });
});
