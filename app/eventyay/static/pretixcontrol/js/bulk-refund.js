const decimalDigit = /\p{Decimal_Number}/u;

function normalizeDecimalDigit(digit) {
  const code = digit.codePointAt(0);
  let blockStart = code;
  // Unicode decimal digits are ordered in runs of ten, including adjacent mathematical digit sets.
  while (decimalDigit.test(String.fromCodePoint(blockStart - 1))) {
    blockStart -= 1;
  }
  return String((code - blockStart) % 10);
}

function parseScaledUnits(raw, scale, roundMode = 'half-up') {
  if (raw === null || raw === undefined) {
    return 0n;
  }
  const text = String(raw).trim().replace(/\s+/g, '').replace(/\p{Decimal_Number}/gu, normalizeDecimalDigit);
  if (!text || text.startsWith('-')) {
    return 0n;
  }
  let normalized = text.startsWith('+') ? text.slice(1) : text;
  if (normalized.includes(',') && normalized.includes('.')) {
    normalized = normalized.lastIndexOf(',') > normalized.lastIndexOf('.')
      ? normalized.replace(/\./g, '').replace(',', '.')
      : normalized.replace(/,/g, '');
  } else if (normalized.includes(',')) {
    normalized = normalized.replace(',', '.');
  }
  if (/^(?:\d+(?:\.\d*)?|\.\d+)e[+-]?\d+$/i.test(normalized)) {
    // The server accepts exponent notation such as 1e2; expand it so the preview matches.
    const expanded = Number(normalized);
    if (!Number.isFinite(expanded) || expanded >= 1e21) {
      return 0n;
    }
    normalized = expanded.toFixed(20);
  }
  if (!/^\d+(?:\.\d*)?$|^\.\d+$/.test(normalized)) {
    return 0n;
  }
  const [intPartRaw = '0', fracPartRaw = ''] = normalized.split('.');
  const intPart = intPartRaw || '0';
  if (scale === 0) {
    let units = BigInt(intPart);
    if (roundMode === 'half-up' && fracPartRaw.length > 0 && Number(fracPartRaw[0]) >= 5) {
      units += 1n;
    }
    return units;
  }
  const kept = fracPartRaw.slice(0, scale).padEnd(scale, '0');
  const nextDigit = fracPartRaw.length > scale ? Number(fracPartRaw[scale]) : 0;
  let units = BigInt(intPart + kept);
  if (roundMode === 'half-up' && nextDigit >= 5) {
    units += 1n;
  }
  return units;
}

function formatScaledUnits(units, decimalPlaces) {
  if (decimalPlaces === 0) {
    return units.toString();
  }
  const str = units.toString().padStart(decimalPlaces + 1, '0');
  return `${str.slice(0, -decimalPlaces)}.${str.slice(-decimalPlaces)}`;
}

function roundHalfUpDiv(numerator, denominator) {
  if (numerator <= 0n || denominator <= 0n) {
    return 0n;
  }
  return (numerator + denominator / 2n) / denominator;
}

function initBulkRefundForm() {
  const form = document.getElementById('bulk-refund-form');
  if (!form) {
    return;
  }

  const decimalPlaces = Number.parseInt(form.dataset.decimalPlaces || '2', 10);
  const currency = form.dataset.currency || '';
  const modeRadios = Array.from(form.querySelectorAll('input[name="mode"]'));
  const methodRadios = Array.from(form.querySelectorAll('input[name="refund_method"]'));
  const partialInput = document.getElementById('id_partial_amount');
  const percentageInput = document.getElementById('id_percentage');
  const manualFallbackCheckbox = document.getElementById('id_manual_fallback');
  const manualFallbackWrap = document.getElementById('bulk-refund-manual-fallback-wrap');
  const manualStateWrap = document.getElementById('bulk-refund-manual-state-wrap');
  const estimatedTotalEl = document.getElementById('bulk-refund-estimated-total');
  const previewRows = Array.from(form.querySelectorAll('[data-order-refundable]'));

  function getSelectedMode() {
    const checked = modeRadios.find((r) => r.checked);
    return checked ? checked.value : 'full';
  }

  function getSelectedMethod() {
    const checked = methodRadios.find((r) => r.checked);
    return checked ? checked.value : '';
  }

  function syncMethodControls() {
    const method = getSelectedMethod();
    const isAuto = method === 'auto';
    const isManual = method === 'manual';

    if (manualFallbackWrap) {
      manualFallbackWrap.hidden = !isAuto;
    }
    if (manualStateWrap) {
      const showManualState = isManual || (isAuto && Boolean(manualFallbackCheckbox && manualFallbackCheckbox.checked));
      manualStateWrap.hidden = !showManualState;
    }
  }

  function syncPreviewAmounts() {
    const mode = getSelectedMode();
    const partialUnits = partialInput ? parseScaledUnits(partialInput.value, decimalPlaces, 'half-up') : 0n;
    const rawPctScaled = percentageInput ? parseScaledUnits(percentageInput.value, 2, 'half-up') : 0n;
    const clampedPctScaled = rawPctScaled > 10000n ? 10000n : rawPctScaled;
    let totalEstimatedUnits = 0n;

    previewRows.forEach((row) => {
      const rawBalance = row.dataset.orderRefundable || '';
      const rawFraction = rawBalance.includes('.') ? rawBalance.split('.')[1].length : 0;
      const rawScale = Math.max(rawFraction, decimalPlaces);
      const rawUnits = parseScaledUnits(rawBalance, rawScale, 'down');
      const scaleFactor = 10n ** BigInt(rawScale - decimalPlaces);
      // The truncated balance is only the cap; percentages use the raw balance, as on the server.
      const availableUnits = rawUnits / scaleFactor;
      let estimateUnits = 0n;
      if (mode === 'full') {
        estimateUnits = availableUnits;
      } else if (mode === 'percentage') {
        const rounded = roundHalfUpDiv(rawUnits * clampedPctScaled, 10000n * scaleFactor);
        estimateUnits = rounded > availableUnits ? availableUnits : rounded;
      } else if (mode === 'partial') {
        estimateUnits = partialUnits > availableUnits ? availableUnits : partialUnits;
      }
      totalEstimatedUnits += estimateUnits;
      const cell = row.querySelector('[data-order-estimated-refund]');
      if (cell) {
        cell.textContent = `${formatScaledUnits(estimateUnits, decimalPlaces)} ${currency}`.trim();
      }
    });

    if (estimatedTotalEl) {
      estimatedTotalEl.textContent = `${formatScaledUnits(totalEstimatedUnits, decimalPlaces)} ${currency}`.trim();
    }
  }

  if (partialInput) {
    partialInput.addEventListener('input', () => {
      const partialRadio = modeRadios.find((r) => r.value === 'partial');
      if (partialRadio) {
        partialRadio.checked = true;
      }
      syncPreviewAmounts();
    });
  }

  if (percentageInput) {
    percentageInput.addEventListener('input', () => {
      const percentageRadio = modeRadios.find((r) => r.value === 'percentage');
      if (percentageRadio) {
        percentageRadio.checked = true;
      }
      syncPreviewAmounts();
    });
  }

  modeRadios.forEach((radio) => {
    radio.addEventListener('change', syncPreviewAmounts);
  });

  methodRadios.forEach((radio) => {
    radio.addEventListener('change', syncMethodControls);
  });

  if (manualFallbackCheckbox) {
    manualFallbackCheckbox.addEventListener('change', syncMethodControls);
  }

  syncMethodControls();
  syncPreviewAmounts();
}

function initBulkRefundPolling() {
  const container = document.querySelector('[data-bulk-refund-poll-url]');
  if (!container) {
    return;
  }

  const pollUrl = container.dataset.bulkRefundPollUrl;
  const unavailableMessage =
    container.dataset.bulkRefundUnavailableMessage || 'Progress updates are currently unavailable.';
  const progressBar = container.querySelector('[data-bulk-refund-progress-bar]');
  const progressText = container.querySelector('[data-bulk-refund-progress-text]');
  const statusNote = container.querySelector('[data-bulk-refund-status-note]');
  let timerId = null;

  function stopPolling(message) {
    if (timerId !== null) {
      window.clearTimeout(timerId);
      timerId = null;
    }
    if (statusNote) {
      statusNote.className = 'text-warning';
      statusNote.textContent = message;
    }
  }

  async function pollStatus() {
    try {
      const response = await fetch(pollUrl, {
        headers: { Accept: 'application/json' },
        credentials: 'same-origin',
      });
      if (response.status === 401 || response.status === 403 || response.status === 404) {
        stopPolling(unavailableMessage);
        return;
      }
      if (!response.ok) {
        throw new Error(`Unexpected HTTP ${response.status} polling bulk refund status`);
      }
      const contentType = response.headers.get('Content-Type') || '';
      if (response.redirected || !contentType.includes('application/json')) {
        // An expired session redirects to the login page, so retrying would never succeed.
        stopPolling(unavailableMessage);
        return;
      }
      const data = await response.json();
      if (progressBar && typeof data.progress_percent === 'number') {
        progressBar.style.width = `${data.progress_percent}%`;
        progressBar.setAttribute('aria-valuenow', String(data.progress_percent));
      }
      if (progressText && typeof data.processed_orders === 'number' && typeof data.total_orders === 'number') {
        progressText.textContent = `${data.processed_orders} / ${data.total_orders}`;
      }
      if (data.status === 'completed' || data.status === 'failed') {
        window.location.reload();
        return;
      }
      timerId = window.setTimeout(pollStatus, 1000);
    } catch (error) {
      console.error('Failed to poll bulk refund batch status:', error);
      timerId = window.setTimeout(pollStatus, 3000);
    }
  }

  timerId = window.setTimeout(pollStatus, 1000);
  window.addEventListener('beforeunload', () => {
    if (timerId !== null) {
      window.clearTimeout(timerId);
    }
  });
}

document.addEventListener('DOMContentLoaded', () => {
  initBulkRefundForm();
  initBulkRefundPolling();
});
