/**
 * Accessible horizontal carousel controls for the common dashboard.
 * Pure ES module — no jQuery, no global state.
 */

const REDUCED_MOTION = window.matchMedia('(prefers-reduced-motion: reduce)');
const OVERFLOW_TOLERANCE = 4;

function initCarousel(root) {
  const track = root.querySelector('[data-carousel-track]');
  const controls = root.querySelector('[data-carousel-controls]');
  const prevBtn = root.querySelector('[data-carousel-prev]');
  const nextBtn = root.querySelector('[data-carousel-next]');
  const statusEl = root.querySelector('[data-carousel-status]');
  const items = Array.from(root.querySelectorAll('[data-carousel-item]'));

  if (!track || items.length <= 1) {
    return;
  }

  let currentIndex = 0;

  const getMaxScroll = () => Math.max(0, track.scrollWidth - track.clientWidth);

  const getItemOffset = (item) => item.offsetLeft - track.offsetLeft;

  const getMaxIndex = () => {
    const maxScroll = getMaxScroll();
    if (maxScroll <= OVERFLOW_TOLERANCE) {
      return 0;
    }
    for (let i = 0; i < items.length; i += 1) {
      if (getItemOffset(items[i]) >= maxScroll - OVERFLOW_TOLERANCE) {
        return i;
      }
    }
    return items.length - 1;
  };

  const syncFromScroll = () => {
    const maxScroll = getMaxScroll();
    const hasOverflow = maxScroll > OVERFLOW_TOLERANCE;

    if (controls) {
      controls.hidden = !hasOverflow;
    }
    if (!hasOverflow) {
      currentIndex = 0;
      return;
    }

    const maxIndex = getMaxIndex();
    if (track.scrollLeft >= maxScroll - OVERFLOW_TOLERANCE) {
      currentIndex = maxIndex;
    } else {
      let nearest = 0;
      let nearestDist = Number.POSITIVE_INFINITY;
      for (let i = 0; i <= maxIndex; i += 1) {
        const dist = Math.abs(getItemOffset(items[i]) - track.scrollLeft);
        if (dist < nearestDist) {
          nearestDist = dist;
          nearest = i;
        }
      }
      currentIndex = nearest;
    }

    if (statusEl) {
      statusEl.textContent = `${currentIndex + 1} / ${maxIndex + 1}`;
    }
    if (prevBtn) {
      prevBtn.disabled = track.scrollLeft <= OVERFLOW_TOLERANCE;
    }
    if (nextBtn) {
      nextBtn.disabled = track.scrollLeft >= maxScroll - OVERFLOW_TOLERANCE;
    }
  };

  const scrollToIndex = (index) => {
    const maxIndex = getMaxIndex();
    const clamped = Math.max(0, Math.min(maxIndex, index));
    currentIndex = clamped;
    const target = items[clamped];
    if (target) {
      const targetLeft = Math.min(getMaxScroll(), getItemOffset(target));
      track.scrollTo({
        left: targetLeft,
        behavior: REDUCED_MOTION.matches ? 'auto' : 'smooth',
      });
    }
    if (statusEl) {
      statusEl.textContent = `${currentIndex + 1} / ${maxIndex + 1}`;
    }
    if (prevBtn) {
      prevBtn.disabled = currentIndex <= 0;
    }
    if (nextBtn) {
      nextBtn.disabled = currentIndex >= maxIndex;
    }
  };

  if (prevBtn) {
    prevBtn.addEventListener('click', () => scrollToIndex(currentIndex - 1));
  }

  if (nextBtn) {
    nextBtn.addEventListener('click', () => scrollToIndex(currentIndex + 1));
  }

  track.addEventListener('keydown', (event) => {
    if (getMaxScroll() <= OVERFLOW_TOLERANCE) {
      return;
    }
    if (event.key === 'ArrowRight') {
      event.preventDefault();
      scrollToIndex(currentIndex + 1);
    } else if (event.key === 'ArrowLeft') {
      event.preventDefault();
      scrollToIndex(currentIndex - 1);
    }
  });

  let scrollTimer = null;
  track.addEventListener('scroll', () => {
    if (scrollTimer !== null) {
      window.clearTimeout(scrollTimer);
    }
    scrollTimer = window.setTimeout(syncFromScroll, 80);
  });

  if (typeof ResizeObserver !== 'undefined') {
    const observer = new ResizeObserver(syncFromScroll);
    observer.observe(track);
  } else {
    window.addEventListener('resize', syncFromScroll);
  }

  syncFromScroll();
}

function initAllCarousels() {
  document.querySelectorAll('[data-dashboard-carousel]').forEach(initCarousel);
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', initAllCarousels);
} else {
  initAllCarousels();
}
