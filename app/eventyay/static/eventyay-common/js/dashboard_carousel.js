/**
 * Accessible horizontal carousel controls for the common dashboard.
 * Pure ES module — no jQuery, no global state, LTR + RTL aware.
 */

const OVERFLOW_TOLERANCE = 4;

function prefersReducedMotion() {
  return (
    typeof window !== 'undefined' &&
    typeof window.matchMedia === 'function' &&
    window.matchMedia('(prefers-reduced-motion: reduce)').matches
  );
}

function isRtlTrack(track) {
  if (typeof window !== 'undefined' && typeof window.getComputedStyle === 'function') {
    return window.getComputedStyle(track).direction === 'rtl';
  }
  return track.dir === 'rtl';
}

function formatStatus(statusEl, current, total) {
  const template = statusEl.dataset?.statusTemplate || '__current__ / __total__';
  return template.replace('__current__', String(current)).replace('__total__', String(total));
}

export function initCarousel(root) {
  const track = root.querySelector('[data-carousel-track]');
  const controls = root.querySelector('[data-carousel-controls]');
  const prevBtn = root.querySelector('[data-carousel-prev]');
  const nextBtn = root.querySelector('[data-carousel-next]');
  const statusEl = root.querySelector('[data-carousel-status]');
  const items = Array.from(root.querySelectorAll('[data-carousel-item]'));

  if (!track || items.length <= 1) {
    if (controls) {
      controls.hidden = true;
    }
    return;
  }

  let currentIndex = 0;

  const getMaxScroll = () => Math.max(0, track.scrollWidth - track.clientWidth);

  const getScrollProgress = () => Math.abs(track.scrollLeft);

  const getItemOffset = (item) => {
    const relativeLeft = item.offsetLeft - track.offsetLeft;
    if (isRtlTrack(track)) {
      return Math.max(0, track.scrollWidth - relativeLeft - item.offsetWidth);
    }
    return Math.max(0, relativeLeft);
  };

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

  const updateStatusAndButtons = (maxIndex, progress, maxScroll) => {
    if (statusEl) {
      statusEl.textContent = formatStatus(statusEl, currentIndex + 1, maxIndex + 1);
    }
    if (prevBtn) {
      prevBtn.disabled = progress <= OVERFLOW_TOLERANCE;
    }
    if (nextBtn) {
      nextBtn.disabled = progress >= maxScroll - OVERFLOW_TOLERANCE;
    }
  };

  const syncFromScroll = () => {
    const maxScroll = getMaxScroll();
    const hasOverflow = maxScroll > OVERFLOW_TOLERANCE;

    if (controls) {
      controls.hidden = !hasOverflow;
    }
    if (!hasOverflow) {
      currentIndex = 0;
      if (prevBtn) {
        prevBtn.disabled = true;
      }
      if (nextBtn) {
        nextBtn.disabled = true;
      }
      return;
    }

    const maxIndex = getMaxIndex();
    const progress = getScrollProgress();
    if (progress >= maxScroll - OVERFLOW_TOLERANCE) {
      currentIndex = maxIndex;
    } else {
      let nearest = 0;
      let nearestDist = Number.POSITIVE_INFINITY;
      for (let i = 0; i <= maxIndex; i += 1) {
        const dist = Math.abs(getItemOffset(items[i]) - progress);
        if (dist < nearestDist) {
          nearestDist = dist;
          nearest = i;
        }
      }
      currentIndex = nearest;
    }

    updateStatusAndButtons(maxIndex, progress, maxScroll);
  };

  const scrollToIndex = (index) => {
    const maxScroll = getMaxScroll();
    if (maxScroll <= OVERFLOW_TOLERANCE) {
      syncFromScroll();
      return;
    }
    const maxIndex = getMaxIndex();
    const clamped = Math.max(0, Math.min(maxIndex, index));
    currentIndex = clamped;
    const target = items[clamped];
    const targetProgress = target ? Math.min(maxScroll, getItemOffset(target)) : 0;
    const targetLeft = isRtlTrack(track) ? -targetProgress : targetProgress;

    if (typeof track.scrollTo === 'function') {
      track.scrollTo({
        left: targetLeft,
        behavior: prefersReducedMotion() ? 'auto' : 'smooth',
      });
    } else {
      track.scrollLeft = targetLeft;
    }

    updateStatusAndButtons(maxIndex, targetProgress, maxScroll);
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
    const rtl = isRtlTrack(track);
    if (event.key === 'ArrowRight') {
      event.preventDefault();
      scrollToIndex(rtl ? currentIndex - 1 : currentIndex + 1);
    } else if (event.key === 'ArrowLeft') {
      event.preventDefault();
      scrollToIndex(rtl ? currentIndex + 1 : currentIndex - 1);
    }
  });

  let scrollTimer = null;
  track.addEventListener('scroll', () => {
    if (scrollTimer !== null) {
      clearTimeout(scrollTimer);
    }
    scrollTimer = setTimeout(syncFromScroll, 80);
  });

  if (typeof ResizeObserver !== 'undefined') {
    const observer = new ResizeObserver(syncFromScroll);
    observer.observe(track);
  } else if (typeof window !== 'undefined') {
    window.addEventListener('resize', syncFromScroll);
  }

  syncFromScroll();
}

export function initAllCarousels() {
  if (typeof document === 'undefined') {
    return;
  }
  document.querySelectorAll('[data-dashboard-carousel]').forEach(initCarousel);
}

if (typeof document !== 'undefined') {
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initAllCarousels);
  } else {
    initAllCarousels();
  }
}
