/*
 * Limit how many variations of a product can be chosen in one order,
 * based on data-variation-max-total on the product's .item-with-variations wrapper.
 */
const DETAILS_SELECTOR = '.item-with-variations[data-variation-max-total]';

// Only the selected quantities count towards the limit: the checkboxes and the quantity inputs.
// Other number inputs, such as the price of a pay-what-you-want variation, are not counted or changed.
// tests/tickets/presale/test_event.py reads this selector, so keep it a single string literal.
const VARIATION_INPUTS_SELECTOR = '.variations input[type=checkbox], .variations input.input-product-count';

const variationInputs = (details) => [...details.querySelectorAll(VARIATION_INPUTS_SELECTOR)];

const selectedAmount = (input) => {
    if (input.type === 'checkbox') {
        return input.checked ? 1 : 0;
    }
    // Number() reads the whole value, so "1e3" counts as 1000 and not as 1 like parseInt() would.
    const value = Number(input.value || 0);
    return Number.isFinite(value) && value > 0 ? Math.floor(value) : 0;
};

const selectionTotal = (details) =>
    variationInputs(details).reduce((total, input) => total + selectedAmount(input), 0);

// Django's JavaScript catalog defines gettext, ngettext and interpolate on window. If it is missing,
// the message is shown in English, so the limit keeps working.
const limitMessage = (details, maxTotal) => {
    const defaultName = typeof window.gettext === 'function' ? window.gettext('this product') : 'this product';
    const productName = (details.getAttribute('data-product-name') || defaultName).trim();
    if (typeof window.ngettext !== 'function' || typeof window.interpolate !== 'function') {
        return `You can only choose a maximum of ${maxTotal} option${maxTotal === 1 ? '' : 's'} for ${productName}.`;
    }
    return window.interpolate(
        window.ngettext(
            'You can only choose a maximum of %(max)s option for %(product)s.',
            'You can only choose a maximum of %(max)s options for %(product)s.',
            maxTotal
        ),
        { max: maxTotal, product: productName },
        true
    );
};

const clearValidity = (details) => {
    variationInputs(details).forEach((input) => input.setCustomValidity(''));
};

const showValidity = (input, message) => {
    if (!input) {
        return;
    }
    input.setCustomValidity(message);
    input.reportValidity();
};

// For each input that was set back within the limit and still shows the message: the value it was set to,
// and the controller that removes the listeners which clear the message.
const corrections = new WeakMap();

const clearCorrection = (input) => {
    const correction = corrections.get(input);
    if (correction) {
        correction.controller.abort();
        corrections.delete(input);
    }
};

// Shows the message on an input that was set back within the limit. Browsers hide the message as soon as
// the input is valid again, so it stays invalid only until the visitor's next action: pressing the mouse or
// a key, or leaving the input. The corrected input therefore never blocks the order.
const showCorrection = (input, message) => {
    // Remove the listeners of a message that is still shown, so they are not added again on every correction.
    clearCorrection(input);
    showValidity(input, message);
    const controller = new AbortController();
    corrections.set(input, { value: input.value, controller });
    const clear = () => {
        input.setCustomValidity('');
        clearCorrection(input);
    };
    input.addEventListener('blur', clear, { signal: controller.signal });
    input.addEventListener('keydown', clear, { signal: controller.signal });
    document.addEventListener('pointerdown', clear, { signal: controller.signal });
};

// Clicking an arrow of a number input fires input, and change when the mouse button is released. When input
// set the value back, the check on change would clear the message straight away, so it is skipped while the
// value is still the one it was set back to.
const isCorrectedValue = (input) => {
    const correction = corrections.get(input);
    return input.type !== 'checkbox' && Boolean(correction) && correction.value === input.value;
};

const showVariations = (details) => {
    if (details.tagName === 'DETAILS') {
        details.open = true;
    }
    details.classList.add('details-open');
    for (const child of details.children) {
        if (child.tagName !== 'SUMMARY') {
            child.style.display = '';
        }
    }
    details.querySelectorAll('a.variation-toggle[data-hide-label]').forEach((toggle) => {
        const label = toggle.querySelector('.variation-toggle-label');
        if (label) {
            label.textContent = toggle.getAttribute('data-hide-label');
        }
        toggle.setAttribute('aria-expanded', 'true');
    });
};

// Returns false and shows a message if more variations are chosen than allowed.
// If the limit was passed by changing changedInput, that input is set back to the most it allows.
const enforceMaximum = (details, changedInput) => {
    clearValidity(details);

    const maxTotal = parseInt(details.getAttribute('data-variation-max-total') || '0', 10);
    if (!maxTotal || maxTotal < 1) {
        return true;
    }

    const total = selectionTotal(details);
    if (total <= maxTotal) {
        return true;
    }

    const message = limitMessage(details, maxTotal);
    showVariations(details);

    if (changedInput) {
        let corrected;
        if (changedInput.type === 'checkbox') {
            corrected = changedInput.checked;
            changedInput.checked = false;
        } else {
            const allowed = String(Math.max(0, maxTotal - (total - selectedAmount(changedInput))));
            corrected = changedInput.value !== allowed;
            changedInput.value = allowed;
        }
        // Setting the value does not fire change, so fire it for main.js to update the order button.
        // It runs this check again, which clears the messages, so the message is shown afterwards.
        // If the other inputs alone are over the limit, nothing was changed and the check fails again,
        // so change is only fired after a correction. Otherwise it would fire again without end.
        if (corrected) {
            changedInput.dispatchEvent(new Event('change', { bubbles: true }));
        }
        showCorrection(changedInput, message);
        return false;
    }

    showValidity(variationInputs(details).find((input) => selectedAmount(input) > 0), message);
    return false;
};

document.querySelectorAll(DETAILS_SELECTOR).forEach((details) => {
    variationInputs(details).forEach((input) => {
        const onChange = () => enforceMaximum(details, input);
        input.addEventListener('change', () => {
            if (!isCorrectedValue(input)) {
                onChange();
            }
        });
        // A checkbox fires input and then change for the same click. Checking it on both would clear the
        // message that the first check showed, so a checkbox is only checked on change.
        if (input.type !== 'checkbox') {
            input.addEventListener('input', onChange);
        }
    });
});

document.querySelectorAll('form').forEach((form) => {
    const limitedProducts = [...form.querySelectorAll(DETAILS_SELECTOR)];
    if (!limitedProducts.length) {
        return;
    }
    form.addEventListener('submit', (event) => {
        if (!limitedProducts.every((details) => enforceMaximum(details, null))) {
            // Also keep the cart's async submit handler on <body> from sending the form.
            event.preventDefault();
            event.stopPropagation();
        }
    });
});
