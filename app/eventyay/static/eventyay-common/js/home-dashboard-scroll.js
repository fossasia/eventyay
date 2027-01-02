document.addEventListener('DOMContentLoaded', () => {
    const grid = document.getElementById('home-component-cards');
    const controls = document.querySelector('.home-component-scroll-controls');
    if (!grid || !controls) return;
    const previous = controls.querySelector('[data-home-scroll="-1"]');
    const next = controls.querySelector('[data-home-scroll="1"]');
    const update = () => {
        const max = grid.scrollWidth - grid.clientWidth;
        const offset = Math.abs(grid.scrollLeft);
        controls.hidden = max <= 1;
        previous.disabled = offset <= 1;
        next.disabled = offset >= max - 1;
    };
    for (const button of [previous, next]) {
        button.addEventListener('click', () => {
            const direction = getComputedStyle(grid).direction === 'rtl' ? -1 : 1;
            const card = grid.querySelector('.td-kpi-card');
            const step = card ? card.getBoundingClientRect().width + parseFloat(getComputedStyle(grid).columnGap || '0') : grid.clientWidth;
            grid.scrollBy({left: Number(button.dataset.homeScroll) * direction * step,
                behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth'});
        });
    }
    grid.addEventListener('scroll', update, {passive: true});
    window.addEventListener('resize', update);
    if (window.ResizeObserver) new ResizeObserver(update).observe(grid);
    update();
});
