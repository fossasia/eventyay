/* Dynamic fee / payout preview on the sell form. */

const form = document.getElementById("resale-sell-form")
if (form) {
    const priceInput = form.querySelector("#id_price")
    const feeEl = document.getElementById("resale-fee")
    const payoutEl = document.getElementById("resale-payout")
    const mode = form.dataset.feeMode || "fixed"
    const fixed = Number(form.dataset.feeFixed || "0")
    const percent = Number(form.dataset.feePercent || "0")
    const currency = form.dataset.currency || ""
    const places = Number(form.dataset.currencyPlaces || "2")
    const maxPrice = Number(form.dataset.maxPrice)
    const factor = 10 ** places

    const formatMoney = (value) => {
        try {
            return new Intl.NumberFormat(undefined, { style: "currency", currency: currency || "EUR", minimumFractionDigits: places, maximumFractionDigits: places }).format(value)
        } catch {
            return `${value.toFixed(places)} ${currency}`.trim()
        }
    }

    const refresh = () => {
        const price = Number(priceInput?.value || "0")
        if (!Number.isFinite(price) || price <= 0 || price > maxPrice || !priceInput?.checkValidity()) {
            if (feeEl) feeEl.textContent = "—"
            if (payoutEl) payoutEl.textContent = "—"
            return
        }
        let fee = mode === "percent" ? (price * percent) / 100 : fixed
        fee = Math.min(fee, price)
        fee = Math.round(fee * factor) / factor
        const payout = Math.round((price - fee) * factor) / factor
        if (feeEl) feeEl.textContent = formatMoney(fee)
        if (payoutEl) {
            payoutEl.replaceChildren()
            const strong = document.createElement("strong")
            strong.textContent = formatMoney(payout)
            payoutEl.appendChild(strong)
        }
    }

    priceInput?.addEventListener("input", refresh)
    refresh()
}
