"""Hints and helpers several adapters share."""

from __future__ import annotations

#: Session ids of web browsers, as the OS reports them (GSMTC AppUserModelIds,
#: executable names, MPRIS player names). A web player lives in one of these,
#: and so does every other tab, which is why a browser is only ever a SHARED
#: hint: the song must agree too before Astra pairs the two.
BROWSER_HINTS = [
    "chrome",
    "chromium",
    "msedge",
    "firefox",
    "308046b0af4a39cb",  # Firefox's AppUserModelId on Windows
    "yandex",
    "yandexbrowser",
    "browser",  # Yandex Browser's executable
    "opera",
    "brave",
    "vivaldi",
    "plasma-browser-integration",
]


def https(url: str) -> str:
    """A cover address as an absolute https URL, or empty."""
    if not url:
        return ""
    if url.startswith("//"):
        return "https:" + url
    if url.startswith("http://"):
        return "https://" + url[len("http://") :]
    if url.startswith("https://"):
        return url
    return "https://" + url
