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
 * The page's own sidebar script then uses window.eventyaySidebarState to
 * save the preference when the toggle is used on a desktop screen.
 */
(function () {
    'use strict';

    var STORAGE_KEY = 'sidebar-minimized';

    function isCollapsed() {
        try {
            return localStorage.getItem(STORAGE_KEY) !== 'false';
        } catch (e) {
            return true;
        }
    }

    function setCollapsed(collapsed) {
        try {
            localStorage.setItem(STORAGE_KEY, collapsed ? 'true' : 'false');
        } catch (e) {
            // Storage can be unavailable (private mode, quota); keep the page state.
        }
    }

    window.eventyaySidebarState = {
        isCollapsed: isCollapsed,
        setCollapsed: setCollapsed,
    };

    var script = document.currentScript;
    var target = script && script.parentElement;
    if (!target) return;

    var mobileQuery = script.getAttribute('data-mobile-query');
    var collapsed = (mobileQuery && window.matchMedia(mobileQuery).matches) || isCollapsed();
    var collapsedClass = script.getAttribute('data-collapsed-class');
    var expandedClass = script.getAttribute('data-expanded-class');
    if (collapsedClass) target.classList.toggle(collapsedClass, collapsed);
    if (expandedClass) target.classList.toggle(expandedClass, !collapsed);
})();
