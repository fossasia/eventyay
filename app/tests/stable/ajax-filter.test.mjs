import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { runInNewContext } from 'node:vm';

const source = readFileSync(
    new URL('../../eventyay/static/eventyay-common/js/ajax-filter.js', import.meta.url),
    'utf8'
);

function createTimerQueue() {
    let nextId = 0;
    const timers = new Map();

    return {
        setTimeout(callback, delay = 0) {
            const id = ++nextId;
            timers.set(id, { callback, delay });
            return id;
        },
        clearTimeout(id) {
            timers.delete(id);
        },
        flush(targetDelay) {
            const entries = Array.from(timers.entries()).filter(
                ([, entry]) => targetDelay === undefined || entry.delay === targetDelay
            );
            entries.forEach(([id]) => timers.delete(id));
            entries.forEach(([, entry]) => entry.callback());
        },
        count(targetDelay) {
            if (targetDelay === undefined) return timers.size;
            return Array.from(timers.values()).filter(entry => entry.delay === targetDelay).length;
        },
        get size() {
            return timers.size;
        },
    };
}

function createMockElement(tagName, { classes = [], attrs = {} } = {}) {
    const el = {
        tagName: tagName.toUpperCase(),
        className: classes.join(' '),
        classList: {
            add(...names) {
                const set = new Set(el.className.split(/\s+/).filter(Boolean));
                names.forEach(n => set.add(n));
                el.className = Array.from(set).join(' ');
            },
            remove(...names) {
                const set = new Set(el.className.split(/\s+/).filter(Boolean));
                names.forEach(n => set.delete(n));
                el.className = Array.from(set).join(' ');
            },
            contains(name) {
                return el.className.split(/\s+/).filter(Boolean).includes(name);
            },
        },
        attributes: { ...attrs },
        children: [],
        style: {},
        parentElement: null,
        textContent: '',
        get id() {
            return this.getAttribute('id') || '';
        },
        get nextSibling() {
            if (!this.parentElement) return null;
            const idx = this.parentElement.children.indexOf(this);
            return idx !== -1 && idx + 1 < this.parentElement.children.length
                ? this.parentElement.children[idx + 1]
                : null;
        },
        get nextElementSibling() {
            return this.nextSibling;
        },
        setAttribute(name, value) {
            this.attributes[name] = String(value);
        },
        getAttribute(name) {
            return Object.prototype.hasOwnProperty.call(this.attributes, name)
                ? this.attributes[name]
                : null;
        },
        removeAttribute(name) {
            delete this.attributes[name];
        },
        matches(selector) {
            if (selector === '[data-ajax-results-region]') {
                return this.getAttribute('data-ajax-results-region') !== null;
            }
            if (selector === '[data-ajax-loading-status]') {
                return this.getAttribute('data-ajax-loading-status') !== null;
            }
            if (selector.startsWith('.')) {
                return this.classList.contains(selector.slice(1));
            }
            return this.tagName.toLowerCase() === selector.toLowerCase();
        },
        closest(selector) {
            const parts = selector.split(/\s+/);
            let cur = this;
            if (parts.length === 2 && parts[0] === '.nav-tabs' && parts[1] === 'a') {
                if (cur.tagName === 'A') {
                    let p = cur.parentElement;
                    while (p) {
                        if (p.classList.contains('nav-tabs')) return cur;
                        p = p.parentElement;
                    }
                }
                return null;
            }
            while (cur) {
                if (cur.matches(selector)) return cur;
                cur = cur.parentElement;
            }
            return null;
        },
        appendChild(child) {
            child.parentElement = this;
            this.children.push(child);
            return child;
        },
        insertBefore(child, referenceNode) {
            child.parentElement = this;
            if (!referenceNode) {
                this.children.push(child);
            } else {
                const idx = this.children.indexOf(referenceNode);
                if (idx === -1) {
                    this.children.push(child);
                } else {
                    this.children.splice(idx, 0, child);
                }
            }
            return child;
        },
        replaceChildren(...nodes) {
            this.children.forEach(c => {
                c.parentElement = null;
            });
            this.children = [];
            nodes.forEach(n => this.appendChild(n));
        },
        replaceWith(replacement) {
            if (!this.parentElement) return;
            const idx = this.parentElement.children.indexOf(this);
            if (idx !== -1) {
                replacement.parentElement = this.parentElement;
                this.parentElement.children[idx] = replacement;
                this.parentElement = null;
            }
        },
        querySelector(selector) {
            for (const child of this.children) {
                if (child.matches(selector)) return child;
                const nested = child.querySelector(selector);
                if (nested) return nested;
            }
            return null;
        },
        querySelectorAll(selector) {
            const results = [];
            for (const child of this.children) {
                if (child.matches(selector)) results.push(child);
                results.push(...child.querySelectorAll(selector));
            }
            return results;
        },
        dispatchEvent() {},
    };
    return el;
}

function createDeferred() {
    let resolve;
    let reject;
    const promise = new Promise((res, rej) => {
        resolve = res;
        reject = rej;
    });
    return { promise, resolve, reject };
}

function createTestEnv({ fetch, DOMParser, isEventsOverview = true } = {}) {
    const timers = createTimerQueue();
    const root = createMockElement('main');
    const tabList = createMockElement('ul', {
        classes: isEventsOverview ? ['nav', 'nav-tabs', 'events-overview-tabs'] : ['nav', 'nav-tabs', 'pfv-tabs'],
    });
    const tabItem = createMockElement('li');
    const tabLink = createMockElement('a', { attrs: { href: '?status=past&tab=past' } });
    tabItem.appendChild(tabLink);
    tabList.appendChild(tabItem);
    root.appendChild(tabList);

    const resultsContainer = createMockElement('div', {
        attrs: { 'data-ajax-results-region': '' },
    });
    const initialRow = createMockElement('table');
    resultsContainer.appendChild(initialRow);
    root.appendChild(resultsContainer);

    const navigationUrls = [];
    const pushedUrls = [];

    const document = {
        readyState: 'loading',
        addEventListener() {},
        createElement(tag) {
            return createMockElement(tag);
        },
        getElementById(id) {
            return root.querySelectorAll('div').find(el => el.getAttribute('id') === id) || null;
        },
        querySelector(selector) {
            return root.querySelector(selector);
        },
        querySelectorAll(selector) {
            return root.querySelectorAll(selector);
        },
    };

    const window = {
        gettext: text => text,
        location: {
            _href: 'https://eventyay.test/common/events/?tab=live',
            origin: 'https://eventyay.test',
            get href() {
                return this._href;
            },
            set href(val) {
                navigationUrls.push(val);
                this._href = val;
            },
        },
        addEventListener() {},
        setTimeout: timers.setTimeout,
        clearTimeout: timers.clearTimeout,
    };

    const context = {
        AbortController,
        DOMException,
        URL,
        URLSearchParams,
        CustomEvent: class CustomEvent {},
        Event: class Event {},
        document,
        window,
        fetch,
        DOMParser,
        history: {
            pushState(_state, _title, url) {
                pushedUrls.push(url);
                window.location._href = new URL(url, window.location.origin).href;
            },
        },
        console: { error() {} },
    };

    runInNewContext(
        `${source}\n;globalThis.__hooks = { fetchAndReplace, handleTabClick, handlePopState, getLoadingStatusRegion, clearLoadingStatus, getActiveController: () => activeRequestController, getActiveResultsContainer: () => activeResultsContainer, REQUEST_TIMEOUT_MS, LOADING_ANNOUNCEMENT_DELAY_MS };`,
        context
    );

    return {
        ...context.__hooks,
        root,
        tabLink,
        resultsContainer,
        timers,
        navigationUrls,
        pushedUrls,
        window,
        createMockElement,
    };
}

function createHtmlParser(resultsElement) {
    return class MockDOMParser {
        parseFromString() {
            return {
                querySelector(selector) {
                    return selector === '[data-ajax-results-region]' ? resultsElement : null;
                },
                querySelectorAll() {
                    return [];
                },
            };
        }
    };
}

test('real AbortController cancellation does not clear newer loading state', async () => {
    const firstSignalStates = [];
    const secondResponse = createDeferred();
    let callCount = 0;

    const fetch = (_url, options) => {
        callCount += 1;
        if (callCount === 1) {
            return new Promise((_resolve, reject) => {
                options.signal.addEventListener('abort', () => {
                    firstSignalStates.push(options.signal.aborted);
                    reject(new DOMException('The operation was aborted.', 'AbortError'));
                });
            });
        }
        return secondResponse.promise;
    };

    const newerResults = createMockElement('div', { attrs: { 'data-ajax-results-region': '' } });
    const env = createTestEnv({ fetch, DOMParser: createHtmlParser(newerResults) });

    const firstReq = env.fetchAndReplace('/events?tab=past', true, null, true);
    // Spinner replaced old table immediately
    assert.equal(env.resultsContainer.getAttribute('aria-busy'), 'true');
    assert.equal(env.resultsContainer.children[0].getAttribute('aria-hidden'), 'true');
    assert.equal(env.resultsContainer.children[0].children[0].className, 'fa fa-spinner fa-spin');

    const secondReq = env.fetchAndReplace('/events?tab=draft', true, null, true);
    // Let abort microtask settle while second request is still pending
    await Promise.resolve();
    await firstReq;

    assert.deepEqual(firstSignalStates, [true]);
    // Newer request's busy state and pending announcement must still be intact
    assert.equal(env.resultsContainer.getAttribute('aria-busy'), 'true');
    assert.equal(env.timers.count(env.LOADING_ANNOUNCEMENT_DELAY_MS), 1);
    assert.equal(env.timers.count(env.REQUEST_TIMEOUT_MS), 1);
    env.timers.flush(env.LOADING_ANNOUNCEMENT_DELAY_MS);
    const statusEl = env.root.querySelector('[data-ajax-loading-status]');
    assert.equal(statusEl.textContent, 'Loading…');
    assert.equal(env.resultsContainer.nextSibling, statusEl);

    secondResponse.resolve({
        ok: true,
        text: () => Promise.resolve('<html>draft</html>'),
    });
    await secondReq;

    assert.equal(env.root.children.includes(newerResults), true);
    assert.equal(statusEl.textContent, 'Events updated.');
    assert.equal(env.getActiveController(), null);
    assert.equal(env.timers.size, 0);
});

test('ignores stale response.text() after newer request succeeds or fails', async () => {
    const firstResponse = createDeferred();
    const firstBody = createDeferred();
    const firstBodyStarted = createDeferred();
    let callCount = 0;

    const fetch = () => {
        callCount += 1;
        if (callCount === 1) {
            return firstResponse.promise;
        }
        return Promise.resolve({ ok: false, status: 503 });
    };

    const staleResults = createMockElement('div', { attrs: { 'data-ajax-results-region': '' } });
    const env = createTestEnv({ fetch, DOMParser: createHtmlParser(staleResults) });

    const olderReq = env.fetchAndReplace('/events?tab=past', true, null, true);
    firstResponse.resolve({
        ok: true,
        text() {
            firstBodyStarted.resolve();
            return firstBody.promise;
        },
    });
    await firstBodyStarted.promise;

    const newerReq = env.fetchAndReplace('/events?tab=draft', true, null, true);
    await newerReq;

    // Newer failed -> navigated to fallback URL and cleared busy state
    assert.deepEqual(env.navigationUrls, ['/events?tab=draft']);
    assert.equal(env.resultsContainer.getAttribute('aria-busy'), null);

    // Late stale body must not replace DOM or re-navigate
    firstBody.resolve('<html>stale</html>');
    await olderReq;
    env.timers.flush();

    assert.equal(env.root.children.includes(staleResults), false);
    assert.deepEqual(env.navigationUrls, ['/events?tab=draft']);
    assert.equal(env.root.querySelector('[data-ajax-loading-status]').textContent, '');
});

test('ignores older non-abort failure after a newer tab request starts', async () => {
    const firstResponse = createDeferred();
    const secondResponse = createDeferred();
    let callCount = 0;

    const fetch = () => {
        callCount += 1;
        return callCount === 1 ? firstResponse.promise : secondResponse.promise;
    };

    const newerResults = createMockElement('div', { attrs: { 'data-ajax-results-region': '' } });
    const env = createTestEnv({ fetch, DOMParser: createHtmlParser(newerResults) });

    const olderReq = env.fetchAndReplace('/events?tab=past', true, null, true);
    const newerReq = env.fetchAndReplace('/events?tab=draft', true, null, true);

    // Older request rejects with a non-abort network error while newer is still loading
    firstResponse.reject(new Error('Network down'));
    await olderReq;

    assert.deepEqual(env.navigationUrls, []);
    assert.equal(env.resultsContainer.getAttribute('aria-busy'), 'true');

    secondResponse.resolve({
        ok: true,
        text: () => Promise.resolve('<html>draft</html>'),
    });
    await newerReq;

    assert.equal(env.root.children.includes(newerResults), true);
    assert.deepEqual(env.navigationUrls, []);
});

test('cleans up loading state when response lacks results container', async () => {
    const fetch = () => Promise.resolve({ ok: true, text: () => Promise.resolve('<html>no region</html>') });
    const env = createTestEnv({ fetch, DOMParser: createHtmlParser(null) });

    await env.fetchAndReplace('/events?tab=past', true, null, true);
    env.timers.flush();

    assert.equal(env.resultsContainer.getAttribute('aria-busy'), null);
    assert.equal(env.root.querySelector('[data-ajax-loading-status]').textContent, '');
    assert.deepEqual(env.navigationUrls, ['/events?tab=past']);
});

test('fast completion cancels deferred loading announcement', async () => {
    const newerResults = createMockElement('div', { attrs: { 'data-ajax-results-region': '' } });
    const fetch = () => Promise.resolve({ ok: true, text: () => Promise.resolve('<html>fast</html>') });
    const env = createTestEnv({ fetch, DOMParser: createHtmlParser(newerResults) });

    await env.fetchAndReplace('/events?tab=past', true, null, true);
    assert.equal(env.timers.size, 0);
    env.timers.flush();

    const statusEl = env.root.querySelector('[data-ajax-loading-status]');
    assert.equal(statusEl.textContent, '');
});

test('scopes spinner to events-overview-tabs and preserves opacity fallback for other tabs', async () => {
    const response = createDeferred();
    const fetch = () => response.promise;
    const newerResults = createMockElement('div', { attrs: { 'data-ajax-results-region': '' } });

    // 1. Events overview tab click -> spinner + aria-busy
    const eventsEnv = createTestEnv({ fetch, DOMParser: createHtmlParser(newerResults), isEventsOverview: true });
    let prevented = false;
    eventsEnv.handleTabClick({
        target: eventsEnv.tabLink,
        preventDefault() {
            prevented = true;
        },
    });
    assert.equal(prevented, true);
    assert.equal(eventsEnv.resultsContainer.getAttribute('aria-busy'), 'true');
    assert.equal(eventsEnv.resultsContainer.style.opacity, '1');

    // 2. Non-events tab click -> opacity 0.5, no spinner, no aria-busy
    const otherEnv = createTestEnv({ fetch, DOMParser: createHtmlParser(newerResults), isEventsOverview: false });
    otherEnv.handleTabClick({
        target: otherEnv.tabLink,
        preventDefault() {},
    });
    assert.equal(otherEnv.resultsContainer.getAttribute('aria-busy'), null);
    assert.equal(otherEnv.resultsContainer.style.opacity, '0.5');
    assert.equal(otherEnv.resultsContainer.children[0].tagName, 'TABLE');

    // 3. Events overview popstate -> spinner + aria-busy
    eventsEnv.handlePopState();
    assert.equal(eventsEnv.resultsContainer.getAttribute('aria-busy'), 'true');

    response.resolve({ ok: true, text: () => Promise.resolve('<html>ok</html>') });
});

test('timeout aborts hanging fetch and falls back to full-page navigation', async () => {
    const fetch = (_url, options) => new Promise((_resolve, reject) => {
        options.signal.addEventListener('abort', () => {
            reject(new DOMException('The operation was aborted.', 'AbortError'));
        });
    });

    const env = createTestEnv({ fetch, DOMParser: createHtmlParser(null) });
    const req = env.fetchAndReplace('/events?tab=past', true, null, true);

    assert.equal(env.resultsContainer.getAttribute('aria-busy'), 'true');
    assert.equal(env.timers.count(env.REQUEST_TIMEOUT_MS), 1);

    env.timers.flush(env.REQUEST_TIMEOUT_MS);
    await req;

    assert.equal(env.resultsContainer.getAttribute('aria-busy'), null);
    assert.equal(env.resultsContainer.style.opacity, '1');
    assert.deepEqual(env.navigationUrls, ['/events?tab=past']);
    assert.equal(env.getActiveController(), null);
    assert.equal(env.timers.size, 0);
});

test('timeout aborts hanging response.text() and falls back without unhandled rejection', async () => {
    const neverBody = createDeferred();
    const bodyStarted = createDeferred();
    const fetch = () => Promise.resolve({
        ok: true,
        text() {
            bodyStarted.resolve();
            return neverBody.promise;
        },
    });

    const env = createTestEnv({ fetch, DOMParser: createHtmlParser(null) });
    const req = env.fetchAndReplace('/events?tab=past', true, null, true);
    await bodyStarted.promise;

    env.timers.flush(env.REQUEST_TIMEOUT_MS);
    await req;

    assert.equal(env.resultsContainer.getAttribute('aria-busy'), null);
    assert.equal(env.resultsContainer.style.opacity, '1');
    assert.deepEqual(env.navigationUrls, ['/events?tab=past']);
    assert.equal(env.getActiveController(), null);
    assert.equal(env.timers.size, 0);

    // Late rejection of the abandoned body promise must not cause an unhandled rejection
    neverBody.reject(new Error('late stream failure'));
    await Promise.resolve();
});

test('timeout of old request does not affect a newer request', async () => {
    const firstResponse = createDeferred();
    const secondResponse = createDeferred();
    let callCount = 0;

    const fetch = (_url, options) => {
        callCount += 1;
        if (callCount === 1) {
            return new Promise((_resolve, reject) => {
                options.signal.addEventListener('abort', () => {
                    reject(new DOMException('The operation was aborted.', 'AbortError'));
                });
                firstResponse.promise.catch(reject);
            });
        }
        return secondResponse.promise;
    };

    const newerResults = createMockElement('div', { attrs: { 'data-ajax-results-region': '' } });
    const env = createTestEnv({ fetch, DOMParser: createHtmlParser(newerResults) });

    const olderReq = env.fetchAndReplace('/events?tab=past', true, null, true);
    const newerReq = env.fetchAndReplace('/events?tab=draft', true, null, true);

    await olderReq;
    assert.deepEqual(env.navigationUrls, []);
    assert.equal(env.resultsContainer.getAttribute('aria-busy'), 'true');
    assert.equal(env.timers.count(env.REQUEST_TIMEOUT_MS), 1);

    secondResponse.resolve({
        ok: true,
        text: () => Promise.resolve('<html>draft</html>'),
    });
    await newerReq;

    assert.equal(env.root.children.includes(newerResults), true);
    assert.deepEqual(env.navigationUrls, []);
    assert.equal(env.timers.size, 0);
});

test('normal successful request clears timeout and does not navigate', async () => {
    const newerResults = createMockElement('div', { attrs: { 'data-ajax-results-region': '' } });
    const fetch = () => Promise.resolve({ ok: true, text: () => Promise.resolve('<html>ok</html>') });
    const env = createTestEnv({ fetch, DOMParser: createHtmlParser(newerResults) });

    await env.fetchAndReplace('/events?tab=past', true, null, true);

    assert.deepEqual(env.navigationUrls, []);
    assert.equal(env.timers.size, 0);
    assert.equal(env.root.children.includes(newerResults), true);
});

test('preserves loading state when search or filter/clear starts during active tab transition', async () => {
    const tabResponse = createDeferred();
    const searchResponse = createDeferred();
    let callCount = 0;

    const fetch = (_url, options) => {
        callCount += 1;
        if (callCount === 1) {
            return new Promise((_resolve, reject) => {
                options.signal.addEventListener('abort', () => {
                    reject(new DOMException('The operation was aborted.', 'AbortError'));
                });
                tabResponse.promise.catch(reject);
            });
        }
        return searchResponse.promise;
    };

    const finalResults = createMockElement('div', { attrs: { 'data-ajax-results-region': '' } });
    const env = createTestEnv({ fetch, DOMParser: createHtmlParser(finalResults) });

    // 1. Tab transition starts with spinner + aria-busy
    const tabReq = env.fetchAndReplace('/events?tab=past', true, null, true);
    env.timers.flush(env.LOADING_ANNOUNCEMENT_DELAY_MS);
    const statusEl = env.root.querySelector('[data-ajax-loading-status]');
    assert.equal(statusEl.textContent, 'Loading…');

    // 2. Search/filter/clear request starts on the same container while tab is still loading
    const searchReq = env.fetchAndReplace('/events?tab=past&q=conf', true, null, false);
    await tabReq;

    // Busy state, spinner, opacity, and live region must all be preserved
    assert.equal(env.resultsContainer.getAttribute('aria-busy'), 'true');
    assert.equal(env.resultsContainer.style.opacity, '1');
    assert.equal(env.resultsContainer.children[0].children[0].className, 'fa fa-spinner fa-spin');
    assert.equal(statusEl.textContent, 'Loading…');

    searchResponse.resolve({
        ok: true,
        text: () => Promise.resolve('<html>filtered</html>'),
    });
    await searchReq;

    assert.equal(env.root.children.includes(finalResults), true);
    assert.equal(finalResults.style.opacity, '1');
    assert.equal(statusEl.textContent, 'Events updated.');
    assert.equal(env.timers.size, 0);
});

test('generic request without active tab loading state dims container and preserves unrelated aria-busy', async () => {
    const response = createDeferred();
    const fetch = () => response.promise;
    const newerResults = createMockElement('div', { attrs: { 'data-ajax-results-region': '' } });
    const env = createTestEnv({ fetch, DOMParser: createHtmlParser(newerResults) });
    env.resultsContainer.setAttribute('aria-busy', 'false');

    const req = env.fetchAndReplace('/events?q=test', true, null, false);

    assert.equal(env.resultsContainer.style.opacity, '0.5');
    assert.equal(env.resultsContainer.getAttribute('aria-busy'), 'false');
    assert.equal(env.resultsContainer.children[0].tagName, 'TABLE');

    response.resolve({
        ok: true,
        text: () => Promise.resolve('<html>ok</html>'),
    });
    await req;

    assert.equal(newerResults.style.opacity, '1');
    assert.equal(env.timers.size, 0);
});

test('same-container supersession keeps newer opacity while different-container supersession restores previous container', async () => {
    const firstResponse = createDeferred();
    const secondResponse = createDeferred();
    const thirdResponse = createDeferred();
    let callCount = 0;

    const fetch = (_url, options) => {
        callCount += 1;
        const deferred = callCount === 1 ? firstResponse : callCount === 2 ? secondResponse : thirdResponse;
        return new Promise((resolve, reject) => {
            options.signal.addEventListener('abort', () => {
                reject(new DOMException('The operation was aborted.', 'AbortError'));
            });
            deferred.promise.then(resolve, reject);
        });
    };

    const tabA = createMockElement('div', { classes: ['tab-pane'], attrs: { id: 'live' } });
    const containerA = createMockElement('div', { attrs: { 'data-ajax-results-region': '' } });
    containerA.appendChild(createMockElement('table'));
    const formA = createMockElement('form', { classes: ['filter-form'] });
    tabA.appendChild(formA);
    tabA.appendChild(containerA);

    const tabB = createMockElement('div', { classes: ['tab-pane'], attrs: { id: 'past' } });
    const containerB = createMockElement('div', { attrs: { 'data-ajax-results-region': '' } });
    containerB.appendChild(createMockElement('table'));
    const formB = createMockElement('form', { classes: ['filter-form'] });
    tabB.appendChild(formB);
    tabB.appendChild(containerB);

    const newResultsA = createMockElement('div', { attrs: { 'data-ajax-results-region': '' } });
    const newResultsB = createMockElement('div', { attrs: { 'data-ajax-results-region': '' } });

    class MultiTabDOMParser {
        parseFromString(html) {
            return {
                getElementById(id) {
                    if (id === 'live' && html.includes('live')) {
                        return {
                            querySelector(sel) {
                                return sel === '[data-ajax-results-region]' ? newResultsA : null;
                            },
                            querySelectorAll() {
                                return [];
                            },
                        };
                    }
                    if (id === 'past' && html.includes('past')) {
                        return {
                            querySelector(sel) {
                                return sel === '[data-ajax-results-region]' ? newResultsB : null;
                            },
                            querySelectorAll() {
                                return [];
                            },
                        };
                    }
                    return null;
                },
                querySelector() {
                    return null;
                },
                querySelectorAll() {
                    return [];
                },
            };
        }
    }

    const env = createTestEnv({ fetch, DOMParser: MultiTabDOMParser });
    env.root.appendChild(tabA);
    env.root.appendChild(tabB);

    // 1. Same-container supersession on containerA: opacity must stay 0.5
    const req1 = env.fetchAndReplace('/events?tab=live&q=1', true, formA, false);
    assert.equal(containerA.style.opacity, '0.5');

    const req2 = env.fetchAndReplace('/events?tab=live&q=2', true, formA, false);
    await req1;
    assert.equal(containerA.style.opacity, '0.5');

    // 2. Different-container supersession from containerA to containerB: containerA must restore to 1
    const req3 = env.fetchAndReplace('/events?tab=past', true, formB, true);
    await req2;
    assert.equal(containerA.style.opacity, '1');
    assert.equal(containerB.getAttribute('aria-busy'), 'true');
    assert.equal(containerB.style.opacity, '1');

    thirdResponse.resolve({
        ok: true,
        text: () => Promise.resolve('<html>past</html>'),
    });
    await req3;

    assert.equal(tabB.children.includes(newResultsB), true);
    assert.equal(env.timers.size, 0);
});

test('popstate resolves tabPane from status query parameter when tab parameter is absent', async () => {
    const fetchCalls = [];
    const response = createDeferred();
    const fetch = url => {
        fetchCalls.push(url);
        return response.promise;
    };

    const livePane = createMockElement('div', { classes: ['tab-pane', 'active'], attrs: { id: 'live' } });
    const liveContainer = createMockElement('div', { attrs: { 'data-ajax-results-region': '' } });
    liveContainer.appendChild(createMockElement('table'));
    livePane.appendChild(liveContainer);

    const pastPane = createMockElement('div', { classes: ['tab-pane'], attrs: { id: 'past' } });
    const pastContainer = createMockElement('div', { attrs: { 'data-ajax-results-region': '' } });
    pastContainer.appendChild(createMockElement('table'));
    pastPane.appendChild(pastContainer);

    const newPastResults = createMockElement('div', { attrs: { 'data-ajax-results-region': '' } });

    class StatusPopstateDOMParser {
        parseFromString() {
            return {
                getElementById(id) {
                    if (id === 'past') {
                        return {
                            querySelector(sel) {
                                return sel === '[data-ajax-results-region]' ? newPastResults : null;
                            },
                            querySelectorAll() {
                                return [];
                            },
                        };
                    }
                    return null;
                },
                querySelector() {
                    return null;
                },
                querySelectorAll() {
                    return [];
                },
            };
        }
    }

    const env = createTestEnv({ fetch, DOMParser: StatusPopstateDOMParser, isEventsOverview: true });
    env.root.appendChild(livePane);
    env.root.appendChild(pastPane);

    // Simulate browser back/forward navigation to ?status=past without ?tab=
    env.window.location._href = 'https://eventyay.test/common/events/?status=past';
    env.handlePopState();

    // Only pastContainer should enter loading state, not liveContainer
    assert.equal(pastContainer.getAttribute('aria-busy'), 'true');
    assert.equal(liveContainer.getAttribute('aria-busy'), null);
    assert.equal(pastPane.classList.contains('active'), true);
    assert.equal(livePane.classList.contains('active'), false);
    assert.deepEqual(fetchCalls, ['https://eventyay.test/common/events/?status=past']);

    response.resolve({
        ok: true,
        text: () => Promise.resolve('<html>past</html>'),
    });
    // Wait for async fetchAndReplace triggered inside handlePopState to settle
    await new Promise(resolve => setTimeout(resolve, 0));

    assert.equal(pastPane.children.includes(newPastResults), true);
    assert.equal(env.timers.size, 0);
});

test('debounces loading announcement with ~200ms delay for fast vs slow requests', async () => {
    // 1. Fast request: resolves before the 200ms debounce timer fires
    const fastDeferred = createDeferred();
    const fastResults = createMockElement('div', { attrs: { 'data-ajax-results-region': '' } });
    let currentFetch = () => fastDeferred.promise;

    const env = createTestEnv({
        fetch: (...args) => currentFetch(...args),
        DOMParser: createHtmlParser(fastResults),
    });

    assert.equal(env.LOADING_ANNOUNCEMENT_DELAY_MS, 200);

    const fastReq = env.fetchAndReplace('/events?tab=past', true, null, true);
    assert.equal(env.timers.count(200), 1);

    const statusEl = env.root.querySelector('[data-ajax-loading-status]');
    assert.equal(statusEl.textContent, '');

    fastDeferred.resolve({
        ok: true,
        text: () => Promise.resolve('<html>fast</html>'),
    });
    await fastReq;

    assert.equal(env.timers.size, 0);
    assert.equal(statusEl.textContent, '');
    // Flushing any remaining timers must not produce a stale "Loading…" announcement
    env.timers.flush();
    assert.equal(statusEl.textContent, '');

    // 2. Slow request: 200ms timer fires while request is still pending
    const slowDeferred = createDeferred();
    const slowResults = createMockElement('div', { attrs: { 'data-ajax-results-region': '' } });
    const slowEnv = createTestEnv({
        fetch: () => slowDeferred.promise,
        DOMParser: createHtmlParser(slowResults),
    });

    const slowReq = slowEnv.fetchAndReplace('/events?tab=draft', true, null, true);
    const slowStatusEl = slowEnv.root.querySelector('[data-ajax-loading-status]');
    assert.equal(slowEnv.timers.count(200), 1);
    assert.equal(slowStatusEl.textContent, '');

    slowEnv.timers.flush(200);
    assert.equal(slowStatusEl.textContent, 'Loading…');

    slowDeferred.resolve({
        ok: true,
        text: () => Promise.resolve('<html>slow</html>'),
    });
    await slowReq;

    assert.equal(slowStatusEl.textContent, 'Events updated.');
    assert.equal(slowEnv.timers.size, 0);
});

test('scopes loading status region to adjacent sibling in a shared parent', () => {
    const env = createTestEnv({ fetch: () => Promise.resolve({ ok: true, text: () => Promise.resolve('') }) });
    const sharedParent = env.createMockElement('div');
    const containerA = env.createMockElement('div', { attrs: { 'data-ajax-results-region': '' } });
    const containerB = env.createMockElement('div', { attrs: { 'data-ajax-results-region': '' } });
    sharedParent.appendChild(containerA);
    sharedParent.appendChild(containerB);

    const statusA = env.getLoadingStatusRegion(containerA);
    assert.ok(statusA);
    assert.equal(statusA.getAttribute('role'), 'status');
    assert.equal(statusA.getAttribute('aria-live'), 'polite');
    assert.equal(statusA.getAttribute('aria-atomic'), 'true');
    assert.equal(statusA.classList.contains('sr-only'), true);
    assert.equal(containerA.nextElementSibling, statusA);

    // Calling again for containerA reuses its adjacent status region
    assert.equal(env.getLoadingStatusRegion(containerA), statusA);

    // Calling for containerB must create a new status region adjacent to containerB, not reuse statusA
    const statusB = env.getLoadingStatusRegion(containerB);
    assert.ok(statusB);
    assert.notEqual(statusB, statusA);
    assert.equal(containerB.nextElementSibling, statusB);

    // Clearing containerB must not clear containerA's status message
    statusA.textContent = 'Loading…';
    statusB.textContent = 'Loading…';
    env.clearLoadingStatus(containerB);
    assert.equal(statusB.textContent, '');
    assert.equal(statusA.textContent, 'Loading…');
});
