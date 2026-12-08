function initRefundStart() {
    const form = document.querySelector('form[data-partial-amount-id][data-mode-name]');

    if (!form) {
        return;
    }

    const partialAmount = document.getElementById(form.dataset.partialAmountId);
    const partialMode = form.querySelector(
        `input[name="${form.dataset.modeName}"][value="partial"]`
    );

    if (partialAmount && partialMode) {
        partialAmount.addEventListener('focus', () => {
            partialMode.checked = true;
        });
    }
}

document.addEventListener('DOMContentLoaded', initRefundStart);
