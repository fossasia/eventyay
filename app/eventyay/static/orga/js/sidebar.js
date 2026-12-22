onReady(() => {
    const element = document.querySelector("[data-toggle=sidebar]")
    const sidebar = document.querySelector("aside.sidebar")
    const navbar = document.querySelector("nav.navbar")
    const cls = "sidebar-uncollapsed"
    const isMobile = () => window.matchMedia("(max-width: 768px)").matches

    let backdrop = null

    const syncMobileSidebarOffset = () => {
        if (!sidebar) return

        if (isMobile() && navbar) {
            const navbarHeight = navbar.getBoundingClientRect().height
            sidebar.style.top = `${navbarHeight}px`
            sidebar.style.height = `calc(100vh - ${navbarHeight}px)`
            if (backdrop) {
                backdrop.style.top = `${navbarHeight}px`
            }
            return
        }

        sidebar.style.removeProperty("top")
        sidebar.style.removeProperty("height")
        if (backdrop) {
            backdrop.style.removeProperty("top")
        }
    }

    if (sidebar) {
        backdrop = document.createElement("div")
        backdrop.className = "sidebar-backdrop"
        backdrop.setAttribute("aria-hidden", "true")
        sidebar.insertAdjacentElement("afterend", backdrop)
        backdrop.addEventListener("click", () => {
            if (!isMobile() || !sidebar.classList.contains(cls)) return
            sidebar.classList.remove(cls)
        })

        syncMobileSidebarOffset()
        window.addEventListener("resize", syncMobileSidebarOffset)
        window.addEventListener("orientationchange", syncMobileSidebarOffset)
    }

    // The saved expanded/collapsed state is already applied while the page is
    // parsed by common/js/sidebarState.js, so nothing jumps on load.
    if (sidebar) {
        // Turn on sidebar motion only after the stored state has been
        // painted, so a page load does not animate the sidebar.
        requestAnimationFrame(() => {
            requestAnimationFrame(() => sidebar.classList.add("sidebar-motion"))
        })
    }
    if (sidebar && element) {
        element.addEventListener("click", () => {
            // A toggle before the deferred class above still animates.
            sidebar.classList.add("sidebar-motion")
            sidebar.classList.toggle(cls)
            // Only a desktop choice is saved, so the mobile menu keeps the desktop preference.
            if (!isMobile() && window.eventyaySidebarState) {
                window.eventyaySidebarState.setCollapsed(
                    !sidebar.classList.contains(cls),
                )
            }
        })
    }

    if (sidebar) {
        document.addEventListener("click", (e) => {
            if (!isMobile() || !sidebar.classList.contains(cls)) return
            if (sidebar.contains(e.target) || element?.contains(e.target)) return
            sidebar.classList.remove(cls)
        })
        sidebar.addEventListener("click", (e) => {
            if (!isMobile()) return
            const link = e.target.closest("a[href]")
            if (link && !link.getAttribute("href").startsWith("#")) {
                sidebar.classList.remove(cls)
            }
        })

    }
})
