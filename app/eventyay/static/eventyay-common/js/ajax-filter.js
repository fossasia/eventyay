const isFilterForm = function(form) {
    const action = form.getAttribute('action');
    if (action && action.includes('/go')) {
        return false;
    }

    return form.classList.contains('filter-form') || form.classList.contains('gc-filter-form') || !!form.querySelector('.filter-form') || !!form.closest('.filter-form');
};

const getFilterForms = function(root = document) {
    return Array.from(root.querySelectorAll('form')).filter(function(form) {
        return isFilterForm(form);
    });
};

const hasAjaxResultsRegion = function(root = document) {
    return !!root.querySelector('[data-ajax-results-region]');
};

const REQUEST_TIMEOUT_MS = 15000;
const LOADING_ANNOUNCEMENT_DELAY_MS = 200;

let activeRequestController = null;
let activeResultsContainer = null;
let loadingStatusTimer = null;

const cancelLoadingStatusTimer = function() {
    if (loadingStatusTimer !== null) {
        window.clearTimeout(loadingStatusTimer);
        loadingStatusTimer = null;
    }
};

const getAdjacentLoadingStatusRegion = function(resultsContainer) {
    const sibling = resultsContainer.nextElementSibling;
    if (sibling && sibling.matches('[data-ajax-loading-status]')) {
        return sibling;
    }
    return null;
};

const getLoadingStatusRegion = function(resultsContainer) {
    const parent = resultsContainer.parentElement;
    if (!parent) {
        return null;
    }

    let statusEl = getAdjacentLoadingStatusRegion(resultsContainer);
    if (!statusEl) {
        statusEl = document.createElement('span');
        statusEl.className = 'sr-only';
        statusEl.setAttribute('data-ajax-loading-status', '');
        statusEl.setAttribute('role', 'status');
        statusEl.setAttribute('aria-live', 'polite');
        statusEl.setAttribute('aria-atomic', 'true');
        parent.insertBefore(statusEl, resultsContainer.nextSibling);
    }

    return statusEl;
};

const clearLoadingStatus = function(resultsContainer) {
    cancelLoadingStatusTimer();
    resultsContainer.removeAttribute('aria-busy');
    const statusEl = getAdjacentLoadingStatusRegion(resultsContainer);
    if (statusEl) {
        statusEl.textContent = '';
    }
};

const finishLoadingStatus = function(statusEl) {
    cancelLoadingStatusTimer();
    if (!statusEl) {
        return;
    }

    // Announce completion only if the loading message was actually spoken.
    statusEl.textContent = statusEl.textContent
        ? (typeof window.gettext === 'function' ? window.gettext('Events updated.') : 'Events updated.')
        : '';
};

const enterLoadingState = function(resultsContainer) {
    cancelLoadingStatusTimer();
    resultsContainer.setAttribute('aria-busy', 'true');
    resultsContainer.style.opacity = '1';

    const statusEl = getLoadingStatusRegion(resultsContainer);
    if (statusEl) {
        statusEl.textContent = '';
        loadingStatusTimer = window.setTimeout(function() {
            loadingStatusTimer = null;
            if (resultsContainer.getAttribute('aria-busy') === 'true') {
                statusEl.textContent = typeof window.gettext === 'function' ? window.gettext('Loading…') : 'Loading…';
            }
        }, LOADING_ANNOUNCEMENT_DELAY_MS);
    }

    const wrapper = document.createElement('div');
    wrapper.className = 'text-center text-muted';
    wrapper.style.padding = '2rem 0';
    wrapper.setAttribute('aria-hidden', 'true');

    const spinner = document.createElement('span');
    spinner.className = 'fa fa-spinner fa-spin';
    wrapper.appendChild(spinner);

    resultsContainer.replaceChildren(wrapper);
    return statusEl;
};

const getTableContainer = function(context) {
    return context.querySelector('.table-responsive') || context.querySelector('table.table') || context.querySelector('.empty-collection');
};

const getExplicitResultsRegion = function(context) {
    return context.querySelector('[data-ajax-results-region]');
};

const getResultsContainer = function(context) {
    const explicitRegion = getExplicitResultsRegion(context);
    if (explicitRegion) {
        return explicitRegion;
    }

    const tableContainer = getTableContainer(context);
    if (!tableContainer) {
        return null;
    }

    return tableContainer.closest('.tab-pane') || tableContainer;
};

const getTabContextFromForm = function(formOrElement) {
    if (!formOrElement) {
        return {
            context: document,
            tabId: null,
        };
    }

    if (formOrElement.classList && formOrElement.classList.contains('tab-pane') && formOrElement.id) {
        return {
            context: formOrElement,
            tabId: formOrElement.id,
        };
    }

    const tabPane = formOrElement.closest ? formOrElement.closest('.tab-pane') : null;
    if (tabPane && tabPane.id) {
        return {
            context: tabPane,
            tabId: tabPane.id,
        };
    }

    return {
        context: document,
        tabId: null,
    };
};

const reinitializeBehaviors = function(resultsContainer) {
    if (typeof window.eventyayInitTimezoneUtilities === 'function') {
        window.eventyayInitTimezoneUtilities();
    }

    if (typeof window.eventyayInitStartpageToggles === 'function') {
        window.eventyayInitStartpageToggles();
    }

    if (typeof window.eventyayInitBatchSelection === 'function') {
        window.eventyayInitBatchSelection(resultsContainer);
    }

    resultsContainer.dispatchEvent(new CustomEvent('eventyay:ajax-results-replaced', {
        bubbles: true,
        detail: {
            container: resultsContainer,
        },
    }));
};

const updateNextInputs = function(url, tabId) {
    const normalizedUrl = new URL(url, window.location.href);
    const nextValue = normalizedUrl.pathname + normalizedUrl.search;
    const root = tabId ? document.getElementById(tabId) : document;

    if (!root) {
        return;
    }

    const unsavedApi = window.eventyayUnsavedChanges;
    const formsToCheck = new Map();
    root.querySelectorAll('input[name="next"]').forEach(function(input) {
        const form = input.form || (typeof input.closest === 'function' ? input.closest('form') : null);
        if (form && !formsToCheck.has(form)) {
            const isDirty = Boolean(unsavedApi && typeof unsavedApi.isDirty === 'function' && unsavedApi.isDirty(form));
            formsToCheck.set(form, isDirty);
        }
        input.value = nextValue;
        if ('defaultValue' in input) {
            input.defaultValue = nextValue;
        }
    });
    formsToCheck.forEach(function(wasDirty, form) {
        if (!wasDirty && unsavedApi && typeof unsavedApi.resetBaseline === 'function') {
            unsavedApi.resetBaseline(form);
        }
    });
};

const syncFilterBadge = function(oldContext, newContext) {
    if (!oldContext || !newContext) return;
    
    const toggle = oldContext.querySelector('[data-advanced-filter-toggle]');
    const newToggle = newContext.querySelector('[data-advanced-filter-toggle]');
    if (!toggle || !newToggle) return;
    toggle.setAttribute('aria-expanded', newToggle.getAttribute('aria-expanded'));

    const newCount = parseInt(newToggle.getAttribute('data-filter-count'), 10) || 0;
    toggle.setAttribute('data-filter-count', String(newCount));

    let badge = toggle.querySelector('[data-advanced-filter-count]');
    if (newCount > 0) {
        if (badge) {
            badge.textContent = String(newCount);
            badge.hidden = false;  
        } else {
            badge = document.createElement('span');
            badge.className = 'badge advanced-filter-badge';
            badge.setAttribute('data-advanced-filter-count', '');
            badge.textContent = String(newCount);
            toggle.appendChild(badge);
        }
    } else if (badge) {
        badge.hidden = true;
        badge.remove();
    }
};

/* Result counts and links that carry the current filters are rendered from the
 * query string, so any of them sitting outside the results region would keep the
 * values of the last full page load. Templates mark those elements to have them
 * taken from the fetched document as well. */
const syncMarkedRegions = function(oldContext, newContext) {
    if (!oldContext || !newContext) return;

    const replacements = new Map();
    newContext.querySelectorAll('[data-ajax-sync]').forEach(function(element) {
        replacements.set(element.getAttribute('data-ajax-sync'), element);
    });

    oldContext.querySelectorAll('[data-ajax-sync]').forEach(function(stale) {
        const fresh = replacements.get(stale.getAttribute('data-ajax-sync'));
        if (fresh) {
            stale.replaceWith(fresh);
        }
    });
};

/**
 * Synchronizes filter form controls from the fetched document into the current DOM form(s).
 * Restores input and select values during browser history navigation (popstate).
 *
 * @param {Element|Document} oldContext - The current container or document.
 * @param {Element|Document} newContext - The freshly fetched container or document.
 */
const syncFormControls = function(oldContext, newContext) {
    if (!oldContext || !newContext) return;

    const oldForms = getFilterForms(oldContext);
    const newForms = getFilterForms(newContext);
    if (!oldForms.length || !newForms.length) return;

    oldForms.forEach(function(oldForm, index) {
        const newForm = newForms[index];
        if (!newForm) return;

        const newControlsMap = new Map();
        newForm.querySelectorAll('input, select, textarea').forEach(function(ctrl) {
            if (ctrl.name) {
                newControlsMap.set(ctrl.name, ctrl);
            }
        });

        oldForm.querySelectorAll('input, select, textarea').forEach(function(oldCtrl) {
            if (!oldCtrl.name || (oldCtrl.type === 'hidden' && oldCtrl.name === 'csrfmiddlewaretoken')) {
                return;
            }
            const newCtrl = newControlsMap.get(oldCtrl.name);
            if (!newCtrl) {
                return;
            }

            if (oldCtrl.type === 'checkbox' || oldCtrl.type === 'radio') {
                if (oldCtrl.checked !== newCtrl.checked) {
                    oldCtrl.checked = newCtrl.checked;
                    oldCtrl.dispatchEvent(new Event('change', { bubbles: true }));
                }
            } else if (oldCtrl.value !== newCtrl.value) {
                oldCtrl.value = newCtrl.value;
                oldCtrl.dispatchEvent(new Event('change', { bubbles: true }));
            }
        });
    });
};

const readResponseTextWithSignal = function(response, signal) {
    if (!signal) {
        return response.text();
    }
    if (signal.aborted) {
        return Promise.reject(new DOMException('The operation was aborted.', 'AbortError'));
    }

    return new Promise(function(resolve, reject) {
        const onAbort = function() {
            reject(new DOMException('The operation was aborted.', 'AbortError'));
        };
        signal.addEventListener('abort', onAbort, { once: true });

        Promise.resolve(response.text()).then(
            function(text) {
                signal.removeEventListener('abort', onAbort);
                resolve(text);
            },
            function(error) {
                signal.removeEventListener('abort', onAbort);
                reject(error);
            }
        );
    });
};

const fetchAndReplace = async function(url, replaceUrlParams, form, showLoadingState = false, options = {}) {
    let target;
    try {
        target = new URL(url, window.location.href);
    } catch (error) {
        console.warn('Invalid AJAX filter URL', error);
        return;
    }
    if (!['http:', 'https:'].includes(target.protocol) || target.origin !== window.location.origin) {
        return;
    }
    url = target.origin + target.pathname + target.search + target.hash;
    const tabContext = getTabContextFromForm(form);
    let resultsContainer = getResultsContainer(tabContext.context);
    let requestController = null;
    let requestTimeoutId = null;
    let timedOut = false;
    let loadingStatus = null;
    if (!resultsContainer) {
        window.location.href = url;
        return;
    }

    const previousContainer = activeResultsContainer;
    if (activeRequestController) {
        activeRequestController.abort();
    }
    if (previousContainer && previousContainer !== resultsContainer) {
        clearLoadingStatus(previousContainer);
        previousContainer.style.opacity = '1';
    }

    const preserveLoadingState = (
        !showLoadingState
        && previousContainer === resultsContainer
        && resultsContainer.getAttribute('aria-busy') === 'true'
    );

    if (showLoadingState) {
        loadingStatus = enterLoadingState(resultsContainer);
    } else if (preserveLoadingState) {
        loadingStatus = getLoadingStatusRegion(resultsContainer);
    } else {
        resultsContainer.style.opacity = '0.5';
    }

    try {
        requestController = new AbortController();
        activeRequestController = requestController;
        activeResultsContainer = resultsContainer;

        requestTimeoutId = window.setTimeout(function() {
            requestTimeoutId = null;
            if (activeRequestController !== requestController) {
                return;
            }
            timedOut = true;
            requestController.abort();
        }, REQUEST_TIMEOUT_MS);

        const response = await fetch(url, {
            method: 'GET',
            credentials: 'same-origin',
            signal: requestController.signal,
        });

        if (activeRequestController !== requestController) {
            return;
        }

        if (!response.ok) {
            throw new Error('Unexpected response status: ' + response.status);
        }

        const data = await readResponseTextWithSignal(response, requestController.signal);
        // A newer request may have superseded this one while reading the body.
        if (activeRequestController !== requestController) {
            return;
        }

        const doc = new DOMParser().parseFromString(data, 'text/html');
        const newContext = tabContext.tabId ? doc.getElementById(tabContext.tabId) : doc;
        const newResultsContainer = newContext ? getResultsContainer(newContext) : null;

        if (!newResultsContainer) {
            clearLoadingStatus(resultsContainer);
            resultsContainer.style.opacity = '1';
            window.location.href = url;
            return;
        }

        const hadFocusInsideResults = resultsContainer.contains(document.activeElement);

        resultsContainer.replaceWith(newResultsContainer);
        resultsContainer = newResultsContainer;
        resultsContainer.style.opacity = '1';
        if (options.announcement) {
            const statusEl = loadingStatus || getLoadingStatusRegion(resultsContainer);
            if (statusEl) {
                cancelLoadingStatusTimer();
                statusEl.textContent = '';
                window.requestAnimationFrame(function() {
                    statusEl.textContent = options.announcement;
                });
            }
        } else {
            finishLoadingStatus(loadingStatus);
        }

        syncFilterBadge(tabContext.context, newContext); 
        syncMarkedRegions(tabContext.context, newContext);

        if (!replaceUrlParams) {
            syncFormControls(tabContext.context, newContext);
        }

        reinitializeBehaviors(resultsContainer);

        if (hadFocusInsideResults) {
            const focusTarget = resultsContainer.querySelector(
                'a[href], button:not([disabled]), input:not([disabled]):not([type="hidden"]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])'
            );
            if (focusTarget) {
                focusTarget.focus({ preventScroll: true });
            } else {
                resultsContainer.setAttribute('tabindex', '-1');
                resultsContainer.focus({ preventScroll: true });
            }
        }

        if (replaceUrlParams) {
            history.pushState({}, '', url);
        }

        updateNextInputs(url, tabContext.tabId);
    } catch (error) {
        if (error instanceof DOMException && error.name === 'AbortError' && !timedOut) {
            return;
        }

        if (activeRequestController !== requestController) {
            return;
        }

        clearLoadingStatus(resultsContainer);
        resultsContainer.style.opacity = '1';
        console.error('AJAX filter update failed', {
            url: url,
            error: error,
        });
        window.location.href = url;
    } finally {
        if (requestTimeoutId !== null) {
            window.clearTimeout(requestTimeoutId);
            requestTimeoutId = null;
        }
        if (requestController && activeRequestController === requestController) {
            activeRequestController = null;
            activeResultsContainer = null;
        }
    }
};

const buildFormUrl = function(form) {
    const action = form.getAttribute('action');
    const url = action || window.location.pathname;
    const params = new URLSearchParams(new FormData(form));
    const currentSort = new URLSearchParams(window.location.search).get('sort');
    if (!action && currentSort && !params.has('sort')) {
        params.set('sort', currentSort);
    }
    const currentOrdering = new URLSearchParams(window.location.search).get('ordering');
    if (!action && currentOrdering && !params.has('ordering')) {
        params.set('ordering', currentOrdering);
    }
    const query = params.toString();
    if (!query) {
        return url;
    }

    return url + (url.includes('?') ? '&' : '?') + query;
};

const handleSubmit = function(event) {
    if (event.defaultPrevented) {
        return;
    }
    const form = event.target.closest('form');
    if (!form || !isFilterForm(form)) {
        return;
    }

    if (event.submitter && event.submitter.getAttribute('formaction')) {
        return;
    }

    event.preventDefault();
    fetchAndReplace(buildFormUrl(form), true, form);
};

const handleClearFilter = function(event) {
    if (event.defaultPrevented) {
        return;
    }
    const clearButton = event.target.closest('.btn-clear-filter');
    if (!clearButton) {
        return;
    }

    const form = clearButton.closest('form');
    if (!form || !isFilterForm(form)) {
        return;
    }

    const url = clearButton.getAttribute('href');
    if (!url) {
        return;
    }

    event.preventDefault();

    form.querySelectorAll('input[type="text"], input[type="search"]').forEach(function(input) {
        input.value = '';
    });

    form.querySelectorAll('select').forEach(function(select) {
        select.value = '';
        select.dispatchEvent(new Event('change', {
            bubbles: true,
        }));
    });

    const clearUrl = new URL(url, window.location.href);
    const tabInput = form.querySelector('input[name="tab"][data-events-overview-tab]');
    if (tabInput && tabInput.value) {
        clearUrl.searchParams.set('tab', tabInput.value);
    }

    fetchAndReplace(clearUrl.pathname + clearUrl.search, true, form);
};

const handlePaginationClick = function(event) {
    if (event.defaultPrevented) {
        return;
    }
    const paginationLink = event.target.closest('.pagination-container a, .pagination a, .gc-pagination a');
    if (!paginationLink) {
        return;
    }

    const url = paginationLink.getAttribute('href');
    if (!url || url === '#') {
        return;
    }

    event.preventDefault();

    const tabPane = paginationLink.closest('.tab-pane');
    const formInTab = tabPane ? tabPane.querySelector('form') : null;
    const defaultForm = getFilterForms()[0] || null;
    fetchAndReplace(url, true, formInTab || tabPane || defaultForm);
};

/**
 * Intercepts clicks on column sort header links within table headers or results regions,
 * loading sorted results asynchronously and updating browser history via pushState.
 *
 * @param {MouseEvent} event - The click event.
 */
const handleSortClick = function(event) {
    if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) {
        return;
    }

    const sortLink = event.target.closest(
        'thead a[href], [data-ajax-results-region] th a[href], [data-ajax-results-region] a[data-ajax-sort-link][href], .table-sort a[href], .gc-sort-arrows a[href]'
    );
    if (!sortLink) {
        return;
    }

    const url = sortLink.getAttribute('href');
    if (!url || url === '#') {
        return;
    }

    if (!url.startsWith('?') && !url.includes('ordering=') && !url.includes('sort=')) {
        return;
    }

    event.preventDefault();

    const tabPane = sortLink.closest('.tab-pane');
    const formInTab = tabPane ? tabPane.querySelector('form') : null;
    const defaultForm = getFilterForms()[0] || null;
    const announcement = sortLink.dataset.ajaxAnnouncement
        || (typeof window.gettext === 'function' ? window.gettext('Results updated.') : 'Results updated.');
    fetchAndReplace(url, true, formInTab || tabPane || defaultForm, false, { announcement: announcement });
};

const syncSelectedEventTab = function(tabId) {
    if (!tabId) {
        return;
    }

    document.querySelectorAll('input[name="tab"][data-events-overview-tab]').forEach(function(input) {
        input.value = tabId;
    });

    document.querySelectorAll('a[data-events-overview-clear]').forEach(function(link) {
        const href = link.getAttribute('href');
        if (!href) {
            return;
        }
        const nextUrl = new URL(href, window.location.href);
        nextUrl.searchParams.set('tab', tabId);
        link.setAttribute('href', nextUrl.pathname + nextUrl.search);
    });
};

const setActiveTabUI = function(tabId) {
    if (!tabId) return;

    // Update the nav-tabs active state
    document.querySelectorAll('.nav-tabs a').forEach(function(link) {
        const href = link.getAttribute('href');
        if (!href) return;
        
        const linkUrl = new URL(href, window.location.href);
        const linkTab = linkUrl.searchParams.get('tab');
        const li = link.closest('li');
        if (li) {
            if (linkTab === tabId) {
                li.classList.add('active');
            } else {
                li.classList.remove('active');
            }
        }
    });

    // Update the tab-panes active state
    document.querySelectorAll('.tab-pane').forEach(function(pane) {
        if (pane.id === tabId) {
            pane.classList.add('active');
        } else {
            pane.classList.remove('active');
        }
    });
};

const handleTabClick = function(event) {
    if (event.defaultPrevented) {
        return;
    }
    const tabLink = event.target.closest('.nav-tabs a');
    if (!tabLink) {
        return;
    }

    const url = tabLink.getAttribute('href');
    if (!url || url.startsWith('#')) {
        // Local Bootstrap tab, let Bootstrap handle it
        return;
    }

    const urlObj = new URL(url, window.location.href);
    const tabParam = urlObj.searchParams.get('tab');
    if (!tabParam) {
        return;
    }

    event.preventDefault();

    setActiveTabUI(tabParam);
    const isEventsOverviewTab = !!tabLink.closest('.events-overview-tabs');
    if (isEventsOverviewTab) {
        syncSelectedEventTab(tabParam);
    }

    const activeTab = document.getElementById(tabParam);
    const targetElement = (activeTab && activeTab.querySelector('form')) || activeTab || null;

    fetchAndReplace(url, true, targetElement, isEventsOverviewTab);
};

const handlePopState = function() {
    const url = new URL(window.location.href, window.location.origin);
    const tabParam = url.searchParams.get('tab');
    let resolvedTab = tabParam;
    const isEventsOverview = !!document.querySelector('.events-overview-tabs');
    if (isEventsOverview) {
        const status = url.searchParams.get('status');
        resolvedTab = tabParam || (status === 'draft' || status === 'past' || status === 'live' ? status : 'live');
        setActiveTabUI(resolvedTab);
        syncSelectedEventTab(resolvedTab);
    } else if (resolvedTab) {
        setActiveTabUI(resolvedTab);
    }
    const tabPane = resolvedTab ? document.getElementById(resolvedTab) : null;
    const activeTab = tabPane || document.querySelector('.tab-pane.active');
    const targetElement = (activeTab && activeTab.querySelector('form')) || activeTab || getFilterForms()[0] || null;

    fetchAndReplace(window.location.href, false, targetElement, isEventsOverview);
};

const initAjaxFilter = function() {
    if (!getFilterForms().length && !hasAjaxResultsRegion()) {
        return;
    }

    document.addEventListener('submit', handleSubmit);
    document.addEventListener('click', handleClearFilter);
    document.addEventListener('click', handlePaginationClick);
    document.addEventListener('click', handleSortClick);
    document.addEventListener('click', handleTabClick);
    window.addEventListener('popstate', handlePopState);
};

if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initAjaxFilter);
} else {
    initAjaxFilter();
}
