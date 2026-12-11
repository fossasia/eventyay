onReady(() => {
    const element = document.querySelector("[data-toggle=sidebar]")
    const sidebar = document.querySelector("aside.sidebar")
    const navbar = document.querySelector("nav.navbar")
    const cls = "sidebar-uncollapsed"
    const isMobile = () => window.matchMedia("(max-width: 768px)").matches
    const syncSidebarInteractivity = () => {
        if (!sidebar) return
        sidebar.inert = isMobile() && !sidebar.classList.contains(cls)
    }

    const syncMobileSidebarOffset = () => {
        if (!sidebar) return

        if (isMobile() && navbar) {
            const navbarHeight = navbar.getBoundingClientRect().height
            sidebar.style.top = `${navbarHeight}px`
            sidebar.style.height = `calc(100vh - ${navbarHeight}px)`
            return
        }

        sidebar.style.removeProperty("top")
        sidebar.style.removeProperty("height")
    }

    if (sidebar) {
        syncMobileSidebarOffset()
        const syncSidebarLayout = () => {
            syncMobileSidebarOffset()
            syncSidebarInteractivity()
        }
        window.addEventListener("resize", syncSidebarLayout)
        window.addEventListener("orientationchange", syncSidebarLayout)
    }

    if (sidebar && localStorage["sidebarVisible"]) {
        sidebar.classList.add(cls)
    }
    syncSidebarInteractivity()
    if (sidebar && element) {
        element.addEventListener("click", () => {
            sidebar.classList.toggle(cls)
            syncSidebarInteractivity()
            localStorage["sidebarVisible"] = sidebar.classList.contains(cls)
                ? "1"
                : ""
        })
    }

    if (sidebar) {
        document.addEventListener("click", (e) => {
            if (!isMobile() || !sidebar.classList.contains(cls)) return
            if (sidebar.contains(e.target) || element?.contains(e.target)) return
            sidebar.classList.remove(cls)
            syncSidebarInteractivity()
            localStorage["sidebarVisible"] = ""
        })
        sidebar.addEventListener("click", (e) => {
            if (!isMobile()) return
            const link = e.target.closest("a[href]")
            if (link && !link.getAttribute("href").startsWith("#")) {
                sidebar.classList.remove(cls)
                syncSidebarInteractivity()
                localStorage["sidebarVisible"] = ""
            }
        })

    }
})
