import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { runInNewContext } from 'node:vm';

const script = readFileSync(new URL('../../eventyay/static/common/js/nav-overflow.js', import.meta.url), 'utf8');

function createNav(initialWidth = 300) {
  const document = { readyState: 'complete', documentElement: { dataset: {} } };
  const window = new EventTarget();
  Object.assign(window, { innerWidth: 800, innerHeight: 600 });
  const frames = new Map();
  let frameId = 0;

  function element(offsetWidth, parentNode = null) {
    const node = new EventTarget();
    const classes = new Set();
    Object.assign(node, {
      parentNode, offsetWidth, dataset: {}, style: {},
      classList: {
        add: name => classes.add(name),
        remove: name => classes.delete(name),
        contains: name => classes.has(name),
        toggle: (name, enabled) => enabled ? classes.add(name) : classes.delete(name),
      },
      contains(child) {
        return child === this || Boolean(child?.parentNode && this.contains(child.parentNode));
      },
      focus() {
        if (!bar.classList.contains('nav-overflow-measuring')) document.activeElement = this;
      },
      appendChild(child) {
        if (child.contains(document.activeElement)) document.activeElement = null;
        child.parentNode = this;
      },
      insertBefore(child) { this.appendChild(child); },
      getBoundingClientRect() { return { left: 0, right: offsetWidth, top: 0, bottom: 30 }; },
    });
    return node;
  }

  const bar = element(300);
  bar.clientWidth = initialWidth;
  const info = element(80, bar);
  const hub = element(120, bar);
  const hubSummary = element(120, hub);
  const hubPanel = element(150, hub);
  const more = element(60, bar);
  const moreSummary = element(60, more);
  const items = element(220, more);
  Object.assign(items, { scrollWidth: 220, scrollHeight: 100, querySelector: () => null });
  hub.querySelector = () => hubPanel;
  more.querySelector = selector => selector === '.nav-overflow-items' ? items : moreSummary;
  bar.querySelector = selector => selector === '.nav-overflow-menu' ? more : hub;
  bar.querySelectorAll = () => [info, hub];
  document.querySelector = () => bar;

  runInNewContext(script, {
    document, window,
    getComputedStyle: () => ({ marginLeft: '0', marginRight: '0' }),
    requestAnimationFrame: callback => { frames.set(++frameId, callback); return frameId; },
    cancelAnimationFrame: id => frames.delete(id),
  });

  function flushFrames() {
    while (frames.size) {
      const [id, callback] = frames.entries().next().value;
      frames.delete(id);
      callback();
    }
  }

  return {
    document, bar, info, hub, hubSummary, more, moreSummary, items,
    resize(width) {
      bar.clientWidth = width;
      window.dispatchEvent(new Event('resize'));
      flushFrames();
    },
    toggle(node, open) {
      node.open = open;
      node.dispatchEvent(new Event('toggle'));
      flushFrames();
    },
  };
}

test('closing the standalone hub after resize moves focus to More', () => {
  const nav = createNav();
  nav.hubSummary.focus();
  nav.toggle(nav.hub, true);
  nav.resize(150);
  assert.equal(nav.hub.parentNode, nav.bar);
  nav.toggle(nav.hub, false);
  assert.equal(nav.hub.parentNode, nav.items);
  assert.equal(nav.document.activeElement, nav.moreSummary);
});

test('resize keeps focus when the hub is unfocused or stays in the bar', () => {
  const nav = createNav();
  nav.hubSummary.focus();
  nav.resize(250);
  assert.equal(nav.document.activeElement, nav.hubSummary);
  nav.info.focus();
  nav.resize(150);
  assert.equal(nav.hub.parentNode, nav.items);
  assert.equal(nav.document.activeElement, nav.info);
});

test('closing More closes its nested hub before deferred reflow restores it', () => {
  const nav = createNav(150);
  nav.toggle(nav.more, true);
  nav.toggle(nav.hub, true);
  nav.resize(300);
  assert.equal(nav.hub.parentNode, nav.items);
  nav.toggle(nav.more, false);
  assert.equal(nav.hub.parentNode, nav.bar);
  assert.equal(nav.hub.open, false);
});

test('reflow closes a nested hub even if the More toggle event has not run yet', () => {
  const nav = createNav(150);
  nav.toggle(nav.more, true);
  nav.toggle(nav.hub, true);
  nav.more.open = false;
  nav.resize(300);
  assert.equal(nav.hub.parentNode, nav.bar);
  assert.equal(nav.hub.open, false);
});
