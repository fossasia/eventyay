/**
 * Accessible horizontal carousel controls for the common dashboard.
 * Pure ES module — no jQuery, no global state.
 */

const REDUCED_MOTION = window.matchMedia('(prefers-reduced-motion: reduce)');

function initCarousel(root) {
  const track = root.querySelector('[data-carousel-track]');
  const prevBtn = root.querySelector('[data-carousel-prev]');
  const nextBtn = root.querySelector('[data-carousel-next]');
  const statusEl = root.querySelector('[data-carousel-status]');
  const items = Array.from(root.querySelectorAll('[data-carousel-item]'));

  if (!track || items.length <= 1) {
    return;
  }

  let currentIndex = 0;

  const updateControls = () => {
    if (statusEl) {
      statusEl.textContent = `${currentIndex + 1} / ${items.length}`;
    }
    if (prevBtn) {
      prevBtn.disabled = currentIndex <= 0;
    }
    if (nextBtn) {
      nextBtn.disabled = currentIndex >= items.length - 1;
    }
  };

  const scrollToIndex = (index) => {
    const clamped = Math.max(0, Math.min(items.length - 1, index));
    currentIndex = clamped;
    const target = items[clamped];
    if (target) {
      track.scrollTo({
        left: target.offsetLeft - track.offsetLeft,
        behavior: REDUCED_MOTION.matches ? 'auto' : 'smooth',
      });
    }
    updateControls();
  };

  if (prevBtn) {
    prevBtn.addEventListener('click', () => scrollToIndex(currentIndex - 1));
  }

  if (nextBtn) {
    nextBtn.addEventListener('click', () => scrollToIndex(currentIndex + 1));
  }

  track.addEventListener('keydown', (event) => {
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
    scrollTimer = window.setTimeout(() => {
      const trackLeft = track.scrollLeft + track.offsetLeft;
      let nearest = 0;
      let nearestDist = Number.POSITIVE_INFINITY;
      items.forEach((item, idx) => {
        const dist = Math.abs(item.offsetLeft - trackLeft);
        if (dist < nearestDist) {
          nearestDist = dist;
          nearest = idx;
        }
      });
      if (nearest !== currentIndex) {
        currentIndex = nearest;
        updateControls();
      }
    }, 80);
  });

  updateControls();
}

function initAllCarousels() {
  document.querySelectorAll('[data-dashboard-carousel]').forEach(initCarousel);
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', initAllCarousels);
} else {
  initAllCarousels();
}
