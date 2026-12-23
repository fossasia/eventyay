const DYNAMIC_SECTION_SELECTORS = ['.team-members-form', '.team-token-form'];
const TEAM_META_SELECTOR = '[data-team-meta]';

export function dynamicSectionSelector(form) {
    return DYNAMIC_SECTION_SELECTORS.find((selector) => form?.matches?.(selector)) || null;
}

/**
 * Replace only the submitted members/token form and the header counters with their
 * refreshed versions, so unsaved Permissions edits and the open section survive.
 * Returns false without touching the DOM when either part is missing on either side.
 */
export function applyTeamSectionUpdate(root, fresh, sectionSelector) {
    if (!root || !fresh || !sectionSelector) {
        return false;
    }
    const pairs = [TEAM_META_SELECTOR, sectionSelector].map((selector) => [
        root.querySelector(selector),
        fresh.querySelector(selector),
    ]);
    if (pairs.some(([current, next]) => !current || !next)) {
        return false;
    }
    for (const [current, next] of pairs) {
        current.replaceWith(next);
    }
    return true;
}
