onReady(() => {
    document
        .querySelector("#direction select")
        .addEventListener("change", (e) => {
            const form = e.target.form
            if (typeof form.requestSubmit === "function") {
                form.requestSubmit()
            } else {
                form.submit()
            }
        })
})
