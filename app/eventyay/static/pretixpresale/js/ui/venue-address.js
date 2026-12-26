const STATUS_TIMEOUT_MS = 2500;

function toSingleLine(address) {
  return address
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter(Boolean)
    .join(", ");
}

function copyWithTextarea(text) {
  // Selecting the helper moves focus to it, so put focus back afterwards.
  const previousFocus = document.activeElement;
  const helper = document.createElement("textarea");
  helper.value = text;
  helper.setAttribute("readonly", "");
  helper.className = "sr-only";
  document.body.appendChild(helper);
  helper.select();
  let copied = false;
  try {
    copied = document.execCommand("copy");
  } catch (error) {
    console.warn("Copying the venue address with execCommand failed", error);
    copied = false;
  }
  helper.remove();
  if (previousFocus instanceof HTMLElement) {
    previousFocus.focus();
  }
  return copied;
}

async function copyText(text) {
  if (navigator.clipboard && window.isSecureContext) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch (error) {
      console.warn("Copying the venue address with the Clipboard API failed, trying the fallback", error);
      return copyWithTextarea(text);
    }
  }
  return copyWithTextarea(text);
}

function showIcon(button, copied) {
  const icon = button.querySelector(".fa");
  if (!icon) return;
  icon.classList.toggle("fa-clipboard", !copied);
  icon.classList.toggle("fa-check", copied);
}

function initCopyButton(button) {
  const status = button.parentElement.querySelector(".venue-copy-status");
  let resetTimer;
  let latestAttempt = 0;

  button.addEventListener("click", async () => {
    latestAttempt += 1;
    const attempt = latestAttempt;
    const copied = await copyText(toSingleLine(button.dataset.address || ""));
    // A newer click started while this one was copying, so its result wins.
    if (attempt !== latestAttempt || !status) return;
    status.textContent = copied ? button.dataset.copiedLabel : button.dataset.failedLabel;
    status.classList.toggle("venue-copy-status-error", !copied);
    button.classList.toggle("venue-copy-address-done", copied);
    showIcon(button, copied);
    window.clearTimeout(resetTimer);
    resetTimer = window.setTimeout(() => {
      status.textContent = "";
      button.classList.remove("venue-copy-address-done");
      showIcon(button, false);
    }, STATUS_TIMEOUT_MS);
  });
}

function initVenueAddress() {
  document.querySelectorAll(".venue-copy-address").forEach(initCopyButton);
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", initVenueAddress);
} else {
  initVenueAddress();
}
