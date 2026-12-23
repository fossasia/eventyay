const STATUS_TIMEOUT_MS = 2500;

function toSingleLine(address) {
  return address
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter(Boolean)
    .join(", ");
}

function copyWithTextarea(text) {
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
    copied = false;
  }
  helper.remove();
  return copied;
}

async function copyText(text) {
  if (navigator.clipboard && window.isSecureContext) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch (error) {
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

  button.addEventListener("click", async () => {
    const copied = await copyText(toSingleLine(button.dataset.address || ""));
    if (!status) return;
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
