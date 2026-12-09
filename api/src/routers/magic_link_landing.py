"""Minimal, private landing page for fragment-based magic links."""

from __future__ import annotations

import base64
import hashlib

from fastapi import APIRouter
from starlette.responses import HTMLResponse

router = APIRouter(tags=["auth"])

_SCRIPT = """(() => {
  "use strict";

  const form = document.getElementById("magic-link-form");
  const button = document.getElementById("continue-button");
  const status = document.getElementById("status-message");
  const fragment = window.location.hash.startsWith("#")
    ? window.location.hash.slice(1)
    : "";
  const match = /^token=([A-Za-z0-9_-]+)$/.exec(fragment);
  const token = match ? match[1] : null;

  if (window.location.hash) {
    history.replaceState(null, "", window.location.pathname + window.location.search);
  }

  function showUnavailable() {
    button.disabled = true;
    status.textContent = "This sign-in link is unavailable. Ask the sender for a new link.";
  }

  function validatedRedirectPath(path) {
    if (
      typeof path !== "string" ||
      !path.startsWith("/") ||
      path.startsWith("//") ||
      path.startsWith("/\\\\")
    ) {
      return null;
    }

    try {
      const target = new URL(path, window.location.origin);
      if (target.origin !== window.location.origin) {
        return null;
      }
      return target.pathname + target.search + target.hash;
    } catch {
      return null;
    }
  }

  if (!token) {
    showUnavailable();
    return;
  }

  async function loadDisplayName() {
    try {
      const response = await fetch("/auth/magic-link/presentation", {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ token }),
      });
      if (response.ok) {
        const { display_name: displayName } = await response.json();
        if (displayName && !button.disabled) {
          button.textContent = "Continue to " + displayName;
        }
      }
    } catch {
      // The optional label never gates the sign-in button.
    }
  }

  button.disabled = false;
  void loadDisplayName();
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    button.disabled = true;
    status.textContent = "Signing you in…";

    try {
      const response = await fetch("/auth/magic-link/redeem", {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ token }),
      });
      if (!response.ok) {
        throw new Error("Magic link redemption failed");
      }

      const payload = await response.json();
      const safePath = validatedRedirectPath(payload.redirect_path);
      if (!safePath) {
        throw new Error("Invalid redirect path");
      }

      window.location.replace(safePath);
    } catch {
      showUnavailable();
    }
  });
})();"""

_SCRIPT_HASH = base64.b64encode(hashlib.sha256(_SCRIPT.encode()).digest()).decode()
_CONTENT_SECURITY_POLICY = (
    "default-src 'none'; "
    "style-src 'unsafe-inline'; "
    f"script-src 'sha256-{_SCRIPT_HASH}'; "
    "connect-src 'self'; "
    "base-uri 'none'; "
    "form-action 'self'; "
    "frame-ancestors 'none'"
)

_PAGE = f"""<!doctype html>
<html lang="en">
  <head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <meta name="referrer" content="no-referrer">
    <title>Continue to Bifrost</title>
    <style>
      :root {{
        color-scheme: dark;
        font-family: Inter, ui-sans-serif, system-ui, sans-serif;
        background: #090b12;
        color: #f6f7fb;
      }}
      * {{ box-sizing: border-box; }}
      body {{
        align-items: center;
        background:
          radial-gradient(circle at 20% 10%, #21295f 0, transparent 36rem),
          radial-gradient(circle at 86% 88%, #253e69 0, transparent 32rem),
          #090b12;
        display: flex;
        justify-content: center;
        margin: 0;
        min-height: 100vh;
        padding: 1.5rem;
      }}
      main {{
        background: rgb(17 20 33 / 88%);
        border: 1px solid rgb(255 255 255 / 12%);
        border-radius: 1.5rem;
        box-shadow: 0 1.5rem 5rem rgb(0 0 0 / 35%);
        max-width: 28rem;
        padding: 2.5rem;
        text-align: center;
        width: 100%;
      }}
      .brand {{
        align-items: center;
        color: #fff;
        display: inline-flex;
        font-size: 1.05rem;
        font-weight: 700;
        gap: .55rem;
        letter-spacing: -.02em;
      }}
      .mark {{
        align-items: center;
        background: linear-gradient(135deg, #7b8cff, #4ed3c4);
        border-radius: .55rem;
        color: #101425;
        display: inline-flex;
        font-size: .85rem;
        font-weight: 900;
        height: 1.8rem;
        justify-content: center;
        width: 1.8rem;
      }}
      h1 {{
        font-size: clamp(1.7rem, 5vw, 2.25rem);
        letter-spacing: -.045em;
        line-height: 1.1;
        margin: 2rem 0 .9rem;
      }}
      p {{
        color: #b7bdcf;
        line-height: 1.55;
        margin: 0;
      }}
      form {{ margin-top: 2rem; }}
      button {{
        background: linear-gradient(135deg, #7d8cff, #5d6ff0);
        border: 0;
        border-radius: .8rem;
        box-shadow: 0 .75rem 1.5rem rgb(86 104 238 / 25%);
        color: #fff;
        cursor: pointer;
        font: inherit;
        font-weight: 700;
        min-height: 3.2rem;
        overflow-wrap: anywhere;
        padding: .75rem 1.25rem;
        transition: filter 150ms ease, transform 150ms ease;
        width: 100%;
      }}
      button:hover:not(:disabled) {{ filter: brightness(1.08); transform: translateY(-1px); }}
      button:focus-visible {{ outline: 3px solid #aab5ff; outline-offset: 3px; }}
      button:disabled {{ cursor: not-allowed; opacity: .55; }}
      .note {{ font-size: .8rem; margin-top: 1.15rem; }}
    </style>
  </head>
  <body>
    <main>
      <div class="brand"><span class="mark" aria-hidden="true">B</span>Bifrost</div>
      <h1>Continue to Bifrost</h1>
      <p id="status-message" role="status" aria-live="polite">Confirm to sign in securely.</p>
      <form id="magic-link-form">
        <button id="continue-button" type="submit" disabled>Continue to Bifrost</button>
      </form>
      <p class="note">This link is for your account and can only be used once.</p>
    </main>
    <script>{_SCRIPT}</script>
  </body>
</html>
"""

_HEADERS = {
    "Cache-Control": "no-store, max-age=0",
    "Content-Security-Policy": _CONTENT_SECURITY_POLICY,
    "Cross-Origin-Opener-Policy": "same-origin",
    "Permissions-Policy": "camera=(), geolocation=(), microphone=()",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
}


@router.get("/auth/magic-link", include_in_schema=False)
async def magic_link_landing() -> HTMLResponse:
    """Render the page that redeems a fragment-only magic-link token."""
    return HTMLResponse(_PAGE, headers=_HEADERS)
