'use strict';

// Behavior:
// - Close dropdowns on outside click
// - Close dropdowns on Escape
// - When a dropdown opens, close other open dropdowns (except ancestors/descendants)

const GLOBAL_INIT_FLAG = 'eventyayDropdownGlobalInit';
const initializedDropdowns = new WeakSet();

const VIEWPORT_PADDING = 8;

const syncDropdownMaxWidth = function() {
    const maxWidth = Math.max(0, document.documentElement.clientWidth - 2 * VIEWPORT_PADDING);
    document.documentElement.style.setProperty('--dropdown-max-width', `${maxWidth}px`);
    return maxWidth;
};

const isVisibleMenu = function(menu) {
    const style = window.getComputedStyle(menu);
    if (style.display === 'none' || style.visibility === 'hidden') {
        return false;
    }
    return menu.getBoundingClientRect().width > 0;
};

const fitOpenDropdowns = function() {
    const maxWidth = syncDropdownMaxWidth();
    const viewportWidth = document.documentElement.clientWidth;
    // A classic scrollbar can occupy the left edge in RTL documents.
    const viewportLeft = document.documentElement.getBoundingClientRect().left;
    const padding = VIEWPORT_PADDING;
    document.querySelectorAll('.dropdown-viewport-shifted').forEach(function(menu) {
        menu.classList.remove('dropdown-viewport-shifted');
        menu.style.removeProperty('--dropdown-viewport-left');
    });
    document.querySelectorAll([
        'details.dropdown[open] > .dropdown-content',
        '.choices.is-open > .choices__list--dropdown',
        '.searchable-select.is-open > .searchable-select__panel',
        '.open > .dropdown-menu:has(> li > a)',
        '.select2-container--open > .select2-dropdown',
        '.twitter-typeahead > :is(.tt-menu, .tt-dropdown-menu)',
    ].join(',')).forEach(function(menu) {
        menu.style.setProperty('--dropdown-max-width', `${maxWidth}px`);
        if (menu.classList.contains('select2-dropdown')) {
            const fieldWidth = (menu.style.width && menu.style.width !== 'max-content')
                ? menu.style.width
                : (menu.style.getPropertyValue('--select2-field-width') || '0px');
            menu.style.setProperty('--select2-field-width', fieldWidth);
            // Override Select2's inline field width without a CSS !important rule.
            menu.style.width = 'max-content';
        }
        if (!isVisibleMenu(menu)) {
            if (menu.matches('.select2-dropdown, .tt-menu, .tt-dropdown-menu')) {
                menuResizeObserver.unobserve(menu);
            }
            return;
        }
        if (menu.matches('.select2-dropdown, .tt-menu, .tt-dropdown-menu')) {
            menuResizeObserver.observe(menu);
        }
        const rect = menu.getBoundingClientRect();
        // After wrapping, keep an above-field Select2 menu aligned to the control.
        if (menu.classList.contains('select2-dropdown--above')) {
            const id = menu.querySelector('.select2-results__options[id]')?.id;
            const field = id && document.querySelector(`.select2-selection[aria-owns="${CSS.escape(id)}"]`)
                ?.closest('.select2-container');
            if (field) {
                const wrapper = menu.parentElement;
                const delta = field.getBoundingClientRect().top - menu.getBoundingClientRect().bottom;
                if (Math.abs(delta) >= 1) {
                    wrapper.style.top = `${wrapper.offsetTop + delta}px`;
                }
            }
        }
        const rightLimit = viewportLeft + viewportWidth - padding;
        const left = Math.max(viewportLeft + padding, Math.min(rect.left, rightLimit - rect.width));
        if (left !== rect.left) {
            const marginLeft = parseFloat(window.getComputedStyle(menu).marginLeft) || 0;
            const offset = menu.offsetLeft - marginLeft + left - rect.left;
            menu.style.setProperty('--dropdown-viewport-left', `${offset}px`);
            menu.classList.add('dropdown-viewport-shifted');
        }
    });
};

let fitFrame = null;
const scheduleDropdownFit = function() {
    if (fitFrame !== null) return;
    fitFrame = requestAnimationFrame(function() {
        fitFrame = null;
        fitOpenDropdowns();
    });
};

// Remote Select2 and Typeahead results can change the menu width after it opens.
const menuResizeObserver = new ResizeObserver(entries => {
    for (const { target } of entries) {
        if (target.isConnected) scheduleDropdownFit();
        else menuResizeObserver.unobserve(target);
    }
});

const getElementTopInContainer = function(element, container) {
    if (element.offsetParent === container) {
        return element.offsetTop;
    }

    const itemRect = element.getBoundingClientRect();
    const containerRect = container.getBoundingClientRect();
    return itemRect.top - containerRect.top + container.scrollTop;
};

const scrollActiveItemsIntoView = function(dropdown) {
    const scrollContainers = dropdown.querySelectorAll('.language-column-scroll');
    if (!scrollContainers.length) return;

    scrollContainers.forEach(function(container) {
        const activeItem = container.querySelector('.dropdown-item.active');
        if (!activeItem) return;

        void container.offsetHeight;
        void activeItem.offsetHeight;

        container.scrollTop = Math.max(0, getElementTopInContainer(activeItem, container));
    });
};

const getOpenDropdowns = function() {
    return document.querySelectorAll('details.dropdown[open]');
};

const closeAllDropdowns = function() {
    getOpenDropdowns().forEach(function(dropdown) {
        dropdown.open = false;
    });
};

const closeOtherDropdowns = function(current) {
    getOpenDropdowns().forEach(function(other) {
        if (other === current) return;
        // Keep ancestors and descendants open to support nested dropdowns.
        if (other.contains(current)) return;
        if (current.contains(other)) return;
        other.open = false;
    });
};

const ensureGlobalListeners = function() {
    if (document.documentElement.dataset[GLOBAL_INIT_FLAG] === '1') {
        return;
    }
    document.documentElement.dataset[GLOBAL_INIT_FLAG] = '1';

    const handlePossibleOutsideInteraction = function(event) {
        getOpenDropdowns().forEach(function(dropdown) {
            if (!dropdown.contains(event.target)) {
                dropdown.open = false;
            }
        });
    };
    document.addEventListener('pointerdown', handlePossibleOutsideInteraction, true);

    document.addEventListener('toggle', scheduleDropdownFit, true);
    document.addEventListener('showDropdown', fitOpenDropdowns);
    document.addEventListener('hideDropdown', scheduleDropdownFit);
    // Choices can restore filtered options without reopening the menu.
    document.addEventListener('addItem', scheduleDropdownFit);
    document.addEventListener('removeItem', scheduleDropdownFit);
    document.addEventListener('eventyay:dropdown-open', fitOpenDropdowns);
    document.addEventListener('focusin', function(event) {
        if (event.target.matches('.select2-search__field, .tt-input')) scheduleDropdownFit();
    });
    document.addEventListener('click', function(event) {
        if (event.target instanceof Element && event.target.closest('.dropdown-toggle, .select2-container')) {
            scheduleDropdownFit();
        }
    }, true);
    document.addEventListener('keydown', function(event) {
        if (event.target instanceof Element && event.target.closest('.dropdown-toggle, .dropdown-menu, .select2-container')) {
            scheduleDropdownFit();
        }
    }, true);
    document.addEventListener('input', function(event) {
        if (event.target instanceof Element
            && event.target.matches('.choices__input, .searchable-select__search, .select2-search__field, .tt-input')) {
            scheduleDropdownFit();
        }
    });
    window.addEventListener('resize', function() {
        syncDropdownMaxWidth();
        scheduleDropdownFit();
    });

    document.addEventListener('keydown', function(event) {
        if (event.key !== 'Escape' && event.key !== 'Esc') return;
        closeAllDropdowns();
    });
};

const initDropdowns = function() {
    syncDropdownMaxWidth();
    ensureGlobalListeners();

    document.querySelectorAll('details.dropdown').forEach(function(dropdown) {
        if (initializedDropdowns.has(dropdown)) return;
        initializedDropdowns.add(dropdown);

        dropdown.addEventListener('toggle', function() {
            if (!dropdown.open) return;
            closeOtherDropdowns(dropdown);
            requestAnimationFrame(function() {
                requestAnimationFrame(function() {
                    if (!dropdown.open) return;
                    scrollActiveItemsIntoView(dropdown);
                });
            });
        });
    });

    // Initialize dashboard dropdown submenu toggle for touch/keyboard devices
    document.querySelectorAll('.dashboard-dropdown-toggle').forEach(function(toggle) {
        toggle.addEventListener('click', function(event) {
            // Only prevent default and toggle on non-hover devices
            // Check if this is a touch device or doesn't support hover
            const supportsHover = window.matchMedia('(hover: hover)').matches;
            if (!supportsHover) {
                event.preventDefault();
                const parent = toggle.closest('.dashboard-dropdown');
                if (parent) {
                    parent.classList.toggle('active');
                    const isExpanded = parent.classList.contains('active');
                    toggle.setAttribute('aria-expanded', isExpanded.toString());
                }
            }
        });

        // Keyboard support (Enter and Space keys)
        toggle.addEventListener('keydown', function(event) {
            if (event.key === 'Enter' || event.key === ' ') {
                event.preventDefault();
                const parent = toggle.closest('.dashboard-dropdown');
                if (parent) {
                    parent.classList.toggle('active');
                    const isExpanded = parent.classList.contains('active');
                    toggle.setAttribute('aria-expanded', isExpanded.toString());
                }
            }
        });
    });

    // Close submenu when clicking outside
    document.addEventListener('click', function(event) {
        if (!event.target.closest('.dashboard-dropdown')) {
            document.querySelectorAll('.dashboard-dropdown.active').forEach(function(dropdown) {
                dropdown.classList.remove('active');
                const toggle = dropdown.querySelector('.dashboard-dropdown-toggle');
                if (toggle) {
                    toggle.setAttribute('aria-expanded', 'false');
                }
            });
        }
    });
};

if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initDropdowns);
} else {
    initDropdowns();
}
