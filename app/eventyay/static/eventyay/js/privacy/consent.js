/*
 * Bootstraps the Klaro consent manager from the admin-managed configuration.
 *
 * Klaro itself is vendored under static/klaro/ and loaded as a UMD bundle, so
 * it is available here as `window.klaro`. The configuration is read from a JSON
 * script tag rather than an inline script, which keeps the page free of inline
 * JavaScript and compatible with a strict CSP.
 */
const configElement = document.getElementById('klaro-config');
const klaro = window.klaro;

const parseSafeHttpUrl = (raw) => {
    if (!raw || !URL.canParse(raw, window.location.href)) {
        return null;
    }
    const parsed = new URL(raw, window.location.href);
    return ['https:', 'http:'].includes(parsed.protocol) ? parsed : null;
};

if (configElement && klaro) {
    const config = JSON.parse(configElement.textContent);

    // Klaro reads the config off window when it renders the banner.
    window.klaroConfig = config;
    klaro.setup(config);

    // Klaro only knows how to link a privacy policy natively, so supplemental
    // legal links (Cookie Policy, Terms of Service) are added to both the
    // notice and the preference modal here. Klaro re-renders its own markup,
    // so the links are restored whenever dropped.
    const rawLinks = Array.isArray(config.eventyayLegalLinks) && config.eventyayLegalLinks.length
        ? config.eventyayLegalLinks
        : (config.eventyayCookiePolicy ? [config.eventyayCookiePolicy] : []);

    const legalLinks = rawLinks
        .map((entry) => {
            const parsed = parseSafeHttpUrl(entry?.url);
            if (!parsed || !entry?.label) {
                return null;
            }
            return {
                href: parsed.href,
                label: String(entry.label),
                inModal: entry.inModal !== false,
            };
        })
        .filter(Boolean);

    if (legalLinks.length) {
        const buildLegalLinksBar = (items) => {
            const container = document.createElement('p');
            container.className = 'eventyay-cookie-policy eventyay-legal-links';
            items.forEach((item) => {
                const link = document.createElement('a');
                link.href = item.href;
                link.textContent = item.label;
                container.appendChild(link);
            });
            return container;
        };

        const modalLinks = legalLinks.filter((item) => item.inModal);

        const ensureLegalLinks = () => {
            const noticeText = document.getElementById('id-cookie-notice');
            if (noticeText && !noticeText.parentElement.querySelector('.eventyay-cookie-policy')) {
                noticeText.after(buildLegalLinksBar(legalLinks));
            }
            if (modalLinks.length) {
                document.querySelectorAll('.cm-header').forEach((header) => {
                    if (!header.querySelector('.eventyay-cookie-policy')) {
                        header.appendChild(buildLegalLinksBar(modalLinks));
                    }
                });
            }
        };

        const klaroRoot = document.getElementById(config.elementID) || document.body;
        new MutationObserver(ensureLegalLinks).observe(klaroRoot, { childList: true, subtree: true });
        ensureLegalLinks();
    }

    // Event delegation covers the footer "Privacy settings" link as well as
    // buttons inside dynamically rendered embed placeholders.
    document.addEventListener('click', (event) => {
        const trigger = event.target.closest?.('[data-privacy-settings]');
        if (!trigger) {
            return;
        }
        event.preventDefault();
        klaro.show(config);
    });

    // Contextual consent: the wrapper stays in the DOM for the life of the page
    // so that accepting a category builds the embed and withdrawing it again
    // tears the embed back down.
    const manager = klaro.getManager(config);

    const buildEmbed = (wrapper) => {
        const safeUrl = parseSafeHttpUrl(wrapper.dataset.consentSrc);
        if (!safeUrl) {
            return null;
        }
        const iframe = document.createElement('iframe');
        iframe.src = safeUrl.href;
        iframe.title = wrapper.dataset.consentTitle || '';
        if (wrapper.dataset.consentFrameId) {
            iframe.id = wrapper.dataset.consentFrameId;
        }
        if (wrapper.dataset.consentFrameClass) {
            iframe.className = wrapper.dataset.consentFrameClass;
        }
        if (wrapper.dataset.consentAllow) {
            iframe.setAttribute('allow', wrapper.dataset.consentAllow);
        }
        iframe.loading = 'lazy';
        iframe.allowFullscreen = true;
        return iframe;
    };

    const syncConsentedEmbeds = () => {
        document.querySelectorAll('[data-consent-embed]').forEach((wrapper) => {
            const placeholder = wrapper.querySelector('[data-consent-placeholder]');
            const iframe = wrapper.querySelector('iframe');
            const consented = manager.getConsent(wrapper.dataset.consentEmbed);

            if (consented && !iframe) {
                const newFrame = buildEmbed(wrapper);
                if (newFrame) {
                    wrapper.appendChild(newFrame);
                    if (placeholder) {
                        placeholder.hidden = true;
                    }
                }
            } else if (!consented && iframe) {
                // Withdrawal: drop the frame so the third party stops loading.
                iframe.remove();
                if (placeholder) {
                    placeholder.hidden = false;
                }
            }
        });
    };

    manager.watch({ update: syncConsentedEmbeds });
    syncConsentedEmbeds();

    // Authenticated server-side sync: anonymous visitors never trigger requests.
    const syncConfig = config.eventyaySync;
    if (syncConfig?.apiUrl) {
        let suppressingSync = false;

        const readCsrfToken = () => {
            const match = document.cookie.match(/(?:^|;\s*)csrftoken=([^;]+)/);
            return match ? decodeURIComponent(match[1]) : '';
        };

        const collectCategoryMap = () => {
            const categories = { necessary: true };
            (config.services || []).forEach((service) => {
                (service.purposes || []).forEach((purpose) => {
                    if (purpose === 'necessary') {
                        return;
                    }
                    const allowed = Boolean(manager.getConsent(service.name));
                    categories[purpose] = Boolean(categories[purpose]) || allowed;
                });
            });
            return categories;
        };

        // Hydrate local Klaro state from the user's saved server record once.
        if (syncConfig.savedCategories && typeof syncConfig.savedCategories === 'object') {
            suppressingSync = true;
            try {
                (config.services || []).forEach((service) => {
                    if (service.required) {
                        manager.updateConsent(service.name, true);
                        return;
                    }
                    const purpose = (service.purposes || [])[0];
                    if (purpose && Object.prototype.hasOwnProperty.call(syncConfig.savedCategories, purpose)) {
                        manager.updateConsent(service.name, Boolean(syncConfig.savedCategories[purpose]));
                    }
                });
                if (typeof manager.saveConsents === 'function') {
                    manager.saveConsents('save');
                }
            } finally {
                suppressingSync = false;
            }
            syncConsentedEmbeds();
        }

        const pushConsentDecision = () => {
            if (suppressingSync) {
                return;
            }
            const csrfToken = readCsrfToken();
            fetch(syncConfig.apiUrl, {
                method: 'POST',
                credentials: 'same-origin',
                headers: {
                    'Content-Type': 'application/json',
                    'X-CSRFToken': csrfToken,
                },
                body: JSON.stringify({
                    categories: collectCategoryMap(),
                    source_page: window.location.pathname,
                }),
            }).catch(() => {
                // Keep UI responsive even if background sync fails.
            });
        };

        manager.watch({
            update: (_obj, name) => {
                if (name === 'saveConsents') {
                    pushConsentDecision();
                }
            },
        });
    }
}
