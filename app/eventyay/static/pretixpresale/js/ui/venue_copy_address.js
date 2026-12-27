// "Copy address" button in the venue section of the event index pages.
// Loaded whenever the event has a location, independently of the map
// (public_geo.js), so it also works when coordinates are missing.

const FEEDBACK_DURATION_MS = 2000;

/** Fallback for non-secure contexts (plain HTTP) and denied clipboard permissions. */
function legacyCopy(text) {
  const previousFocus = document.activeElement;
  const helper = document.createElement("textarea");
  helper.value = text;
  helper.setAttribute("readonly", "");
  helper.setAttribute("aria-hidden", "true");
  helper.style.position = "fixed";
  helper.style.top = "0";
  helper.style.left = "-9999px";
  document.body.appendChild(helper);
  helper.focus({ preventScroll: true });
  helper.select();
  try {
    return document.execCommand("copy");
  } catch (error) {
    console.error("Venue address: legacy clipboard copy failed", error);
    return false;
  } finally {
    helper.remove();
    if (previousFocus instanceof HTMLElement) {
      previousFocus.focus({ preventScroll: true });
    }
  }
}

async function copyText(text) {
  if (navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch (error) {
      console.warn("Venue address: navigator.clipboard.writeText failed, using fallback", error);
    }
  }
  return legacyCopy(text);
}

function initCopyButton(button) {
  const label = button.querySelector(".venue-copy-address-label");
  // The live region is a sibling inside the same actions row, linked by id.
  const status = button.getAttribute("aria-controls")
    ? document.getElementById(button.getAttribute("aria-controls"))
    : null;
  const defaultLabel = label?.textContent ?? "";
  let resetTimer = null;
  let feedbackFrame = null;
  let copyAttempt = 0;

  const showFeedback = (succeeded) => {
    const message = succeeded
      ? button.dataset.copiedText || "Copied"
      : button.dataset.failedText || "Copy failed";
    button.classList.toggle("is-copied", succeeded);
    button.classList.toggle("is-copy-failed", !succeeded);
    if (label) label.textContent = message;
    if (status) {
      // Clear first so repeated clicks are announced again.
      status.textContent = "";
      if (feedbackFrame !== null) cancelAnimationFrame(feedbackFrame);
      feedbackFrame = requestAnimationFrame(() => {
        status.textContent = message;
        feedbackFrame = null;
      });
    }
    clearTimeout(resetTimer);
    resetTimer = setTimeout(() => {
      if (feedbackFrame !== null) {
        cancelAnimationFrame(feedbackFrame);
        feedbackFrame = null;
      }
      button.classList.remove("is-copied", "is-copy-failed");
      if (label) label.textContent = defaultLabel;
      if (status) status.textContent = "";
    }, FEEDBACK_DURATION_MS);
  };

  button.addEventListener("click", async () => {
    const text = button.dataset.address ?? "";
    if (!text) return;
    const attempt = ++copyAttempt;
    const succeeded = await copyText(text);
    if (attempt === copyAttempt) showFeedback(succeeded);
  });
}

function init() {
  document.querySelectorAll(".venue-copy-address").forEach(initCopyButton);
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", init);
} else {
  init();
}
