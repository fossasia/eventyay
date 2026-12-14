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
        const selectPartialMode = () => {
            partialMode.checked = true;
        };

        partialAmount.addEventListener('input', selectPartialMode);
    }
}

document.addEventListener('DOMContentLoaded', initRefundStart);
