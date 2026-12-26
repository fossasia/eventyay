onReady(() => {
    const select = document.querySelector("#direction select")
    if (!select || !select.form) {
        return
    }
    let committedValue = select.value
    select.form.addEventListener("unsavedchanges:stay", () => {
        select.value = committedValue
    })
    select.addEventListener("change", (e) => {
        const form = e.target.form
        if (typeof form.requestSubmit === "function") {
            form.requestSubmit()
        } else {
            form.submit()
        }
    })
})
