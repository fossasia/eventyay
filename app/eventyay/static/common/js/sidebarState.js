/*
 * One expanded/collapsed sidebar preference for every organizer area:
 * Home, Tickets, Talks, Video and the plugin pages built on top of them.
 * The Video webapp reads and writes the same key, see
 * webapp/video/src/lib/sidebarState.js.
 *
 * Include this script synchronously (no defer/async) as the first child of
 * the element that carries the sidebar state class. It sets that class while
 * the page is still being parsed, so the sidebar is painted in its saved
 * state right away instead of switching once the page has loaded:
 *
 *   data-collapsed-class  class the parent has while the sidebar is collapsed
 *   data-expanded-class   class the parent has while the sidebar is expanded
 *   data-mobile-query     media query under which the sidebar starts closed
 *
 * It is a classic script, not an ES module: module scripts are deferred until
 * the page is parsed, which is exactly the jump this script avoids. The block
 * keeps its names out of the global scope; the page's own sidebar script uses
 * window.eventyaySidebarState to save the preference when the toggle is used
 * on a desktop screen.
 */
{
    const STORAGE_KEY = 'sidebar-minimized';

    const isCollapsed = () => {
        try {
            return localStorage.getItem(STORAGE_KEY) !== 'false';
        } catch (error) {
            console.warn('Could not read the saved sidebar state; showing it collapsed.', error);
            return true;
        }
    };

    const setCollapsed = (collapsed) => {
        try {
            localStorage.setItem(STORAGE_KEY, collapsed ? 'true' : 'false');
        } catch (error) {
            console.warn('Could not save the sidebar state.', error);
        }
    };

    window.eventyaySidebarState = { isCollapsed, setCollapsed };

    const script = document.currentScript;
    const target = script && script.parentElement;
    if (target) {
        const collapsedClass = script.getAttribute('data-collapsed-class');
        const expandedClass = script.getAttribute('data-expanded-class');
        const mobileQuery = script.getAttribute('data-mobile-query');
        const mobile = mobileQuery ? window.matchMedia(mobileQuery) : null;

        const applyState = () => {
            const collapsed = (mobile && mobile.matches) || isCollapsed();
            if (collapsedClass) target.classList.toggle(collapsedClass, collapsed);
            if (expandedClass) target.classList.toggle(expandedClass, !collapsed);
        };

        applyState();
        // Crossing the breakpoint (resize, rotation) gives the same state as loading the
        // page at that width: closed on mobile, the saved preference on desktop.
        if (mobile) mobile.addEventListener('change', applyState);
    }
}
