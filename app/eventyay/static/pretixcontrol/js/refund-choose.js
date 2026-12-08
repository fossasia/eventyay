function parseAmount(raw) {
    if (raw === null || raw === undefined) {
        return 0;
    }
    const text = String(raw).trim().replace(/\s+/g, '');
    if (!text) {
        return 0;
    }
    let normalized = text;
    if (text.includes(',') && text.includes('.')) {
        normalized = text.lastIndexOf(',') > text.lastIndexOf('.')
            ? text.replace(/\./g, '').replace(',', '.')
            : text.replace(/,/g, '');
    } else if (text.includes(',')) {
        normalized = text.replace(',', '.');
    }
    const value = Number.parseFloat(normalized);
    return Number.isFinite(value) && value > 0 ? value : 0;
}

function formatAmount(value, decimalPlaces) {
    return value.toFixed(decimalPlaces);
}

function getCardAmount(card) {
    const textInput = card.querySelector('[data-refund-amount-input]');
    if (textInput) {
        return parseAmount(textInput.value);
    }
    const fullCheckbox = card.querySelector('[data-refund-full-checkbox]');
    if (fullCheckbox && fullCheckbox.checked) {
        return parseAmount(fullCheckbox.value);
    }
    return 0;
}

function clearCardAmount(card) {
    const textInput = card.querySelector('[data-refund-amount-input]');
    if (textInput) {
        textInput.value = '';
    }
    const fullCheckbox = card.querySelector('[data-refund-full-checkbox]');
    if (fullCheckbox) {
        fullCheckbox.checked = false;
    }
}

function setCardToTarget(card, targetAmount, decimalPlaces) {
    const maxAmount = parseAmount(card.dataset.maxAmount);
    const amountToSet = maxAmount > 0 ? Math.min(targetAmount, maxAmount) : targetAmount;
    const textInput = card.querySelector('[data-refund-amount-input]');
    if (textInput) {
        textInput.value = formatAmount(amountToSet, decimalPlaces);
        return;
    }
    const fullCheckbox = card.querySelector('[data-refund-full-checkbox]');
    if (fullCheckbox) {
        fullCheckbox.checked = true;
    }
}

function initRefundChooser() {
    const form = document.getElementById('refund-choose-form');
    if (!form) {
        return;
    }

    const targetAmount = parseAmount(form.dataset.targetAmount);
    const decimalPlaces = Number.parseInt(form.dataset.decimalPlaces || '2', 10);
    const currency = form.dataset.currency || '';
    const cards = Array.from(form.querySelectorAll('.refund-option-card[data-refund-option]'));
    const splitToggle = document.getElementById('refund-split-toggle');
    const summaryText = document.getElementById('refund-summary-allocation');
    const statusPill = document.getElementById('refund-summary-status');
    const tolerance = Math.pow(10, -decimalPlaces) / 2;

    const labelMatched = form.dataset.labelMatched || 'Ready';
    const labelRemaining = form.dataset.labelRemaining || 'Remaining:';
    const labelExcess = form.dataset.labelExcess || 'Over-allocated by:';
    const labelNone = form.dataset.labelNone || 'No method selected';

    function syncUI() {
        const activeCards = [];
        let totalSelected = 0;

        cards.forEach((card) => {
            const amount = getCardAmount(card);
            const isSelected = amount > 0;
            card.classList.toggle('is-selected', isSelected);
            const radio = card.querySelector('.refund-method-radio');
            if (radio) {
                radio.checked = isSelected && !splitToggle?.checked;
            }
            if (isSelected) {
                totalSelected += amount;
                activeCards.push({
                    label: card.dataset.optionLabel || '',
                    amount,
                });
            }
        });

        if (summaryText) {
            if (activeCards.length === 0) {
                summaryText.textContent = labelNone;
            } else {
                summaryText.textContent = activeCards
                    .map((item) => `${formatAmount(item.amount, decimalPlaces)} ${currency} — ${item.label}`)
                    .join(' + ');
            }
        }

        if (statusPill) {
            const diff = targetAmount - totalSelected;
            if (Math.abs(diff) <= tolerance) {
                statusPill.textContent = labelMatched;
                statusPill.classList.remove('is-mismatch');
                statusPill.classList.add('is-matched');
            } else if (diff > 0) {
                statusPill.textContent = `${labelRemaining} ${formatAmount(diff, decimalPlaces)} ${currency}`;
                statusPill.classList.remove('is-matched');
                statusPill.classList.add('is-mismatch');
            } else {
                statusPill.textContent = `${labelExcess} ${formatAmount(-diff, decimalPlaces)} ${currency}`;
                statusPill.classList.remove('is-matched');
                statusPill.classList.add('is-mismatch');
            }
        }
    }

    function selectSingleCard(chosenCard) {
        if (chosenCard.classList.contains('is-disabled')) {
            return;
        }
        cards.forEach((card) => {
            if (card === chosenCard) {
                setCardToTarget(card, targetAmount, decimalPlaces);
            } else {
                clearCardAmount(card);
            }
        });
        syncUI();
    }

    const initialActiveCount = cards.filter((card) => getCardAmount(card) > 0).length;
    if (splitToggle) {
        splitToggle.checked = initialActiveCount > 1;
        form.classList.toggle('is-split-mode', splitToggle.checked);
        splitToggle.addEventListener('change', () => {
            const isSplit = splitToggle.checked;
            form.classList.toggle('is-split-mode', isSplit);
            if (!isSplit) {
                const firstActive = cards.find((card) => getCardAmount(card) > 0);
                if (firstActive) {
                    selectSingleCard(firstActive);
                    return;
                }
            }
            syncUI();
        });
    }

    cards.forEach((card) => {
        if (card.classList.contains('is-disabled')) {
            return;
        }
        const radio = card.querySelector('.refund-method-radio');
        const fullCheckbox = card.querySelector('[data-refund-full-checkbox]');
        if (radio) {
            radio.addEventListener('change', () => {
                if (radio.checked) {
                    if (splitToggle) {
                        splitToggle.checked = false;
                        form.classList.remove('is-split-mode');
                    }
                    selectSingleCard(card);
                }
            });
        }

        card.addEventListener('click', (event) => {
            if (splitToggle?.checked) {
                return;
            }
            if (event.target.closest('label')?.querySelector('[data-refund-full-checkbox]') && event.target !== fullCheckbox) {
                // Forwarding the label click would untick the box that selectSingleCard() just ticked.
                event.preventDefault();
                selectSingleCard(card);
                return;
            }
            const interactive = event.target.closest('input, select, textarea, button, a, label');
            if (interactive && interactive !== radio && !interactive.classList.contains('refund-option-title')) {
                if (getCardAmount(card) === 0 && !interactive.matches('[data-refund-amount-input], [data-refund-full-checkbox]')) {
                    selectSingleCard(card);
                }
                return;
            }
            selectSingleCard(card);
        });

        const textInput = card.querySelector('[data-refund-amount-input]');
        if (textInput) {
            textInput.addEventListener('input', () => {
                const activeNow = cards.filter((c) => getCardAmount(c) > 0).length;
                if (activeNow > 1 && splitToggle && !splitToggle.checked) {
                    splitToggle.checked = true;
                    form.classList.add('is-split-mode');
                }
                syncUI();
            });
        }

        if (fullCheckbox) {
            fullCheckbox.addEventListener('change', () => {
                const activeNow = cards.filter((c) => getCardAmount(c) > 0).length;
                if (activeNow > 1 && splitToggle && !splitToggle.checked) {
                    splitToggle.checked = true;
                    form.classList.add('is-split-mode');
                }
                syncUI();
            });
        }
    });

    let submitted = false;
    form.addEventListener('submit', (event) => {
        // A second click would post the same refund again; the server rejects it, but only after a round-trip.
        if (submitted) {
            event.preventDefault();
            return;
        }
        submitted = true;
    });
    // Re-arm the form when the browser restores this page from its back/forward cache.
    window.addEventListener('pageshow', () => {
        submitted = false;
    });

    syncUI();
}

document.addEventListener('DOMContentLoaded', initRefundChooser);
