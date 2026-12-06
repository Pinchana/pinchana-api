"""Resolve Instagram share tokens to their destination before scraping."""

import re
from urllib.parse import SplitResult, urljoin, urlsplit

import httpx
from fastapi import HTTPException

from .stories import parse_story_link

_HOSTS = {"instagram.com", "www.instagram.com", "m.instagram.com"}
_SHARE_PATH = re.compile(r"/share/(?:(?:p|reels?)/)?[A-Za-z0-9_-]{1,128}/?")
_POST_PATH = re.compile(r"/(?:[A-Za-z0-9_.]+/)?(?:p|reels?|tv)/[A-Za-z0-9_-]{1,128}/?")
_REDIRECT_STATUSES = {301, 302, 303, 307, 308}


def _validate_url(url: str) -> SplitResult:
    try:
        parsed = urlsplit(url)
        if (
            parsed.scheme == "https"
            and parsed.hostname in _HOSTS
            and parsed.username is None
            and parsed.port in (None, 443)
            and not any(char.isspace() or ord(char) < 32 for char in url)
            and "\\" not in url
        ):
            return parsed
    except ValueError:
        pass
    raise HTTPException(400, detail="Invalid Instagram share URL or redirect.")


async def resolve_share_link(
    url: str, *, transport: httpx.AsyncBaseTransport | None = None
) -> str:
    if url.startswith("http://"):
        url = f"https://{url.removeprefix('http://')}"
    if not _SHARE_PATH.fullmatch(_validate_url(url).path):
        raise HTTPException(400, detail="Invalid Instagram share URL format.")

    try:
        async with httpx.AsyncClient(
            transport=transport, timeout=5, headers={"User-Agent": "Mozilla/5.0"},
        ) as client:
            for _ in range(3):
                # Read only the redirect headers, and validate every hop before making another request.
                async with client.stream("GET", url, follow_redirects=False) as response:
                    status = response.status_code
                    location = response.headers.get("location")
                if status in {403, 429} or status >= 500:
                    raise HTTPException(503, detail="Instagram share link resolution is temporarily unavailable.")
                if status not in _REDIRECT_STATUSES or not location:
                    break
                try:
                    url = urljoin(url, location)
                except ValueError as exc:
                    raise HTTPException(400, detail="Invalid Instagram share redirect.") from exc
                path = _validate_url(url).path
                if _SHARE_PATH.fullmatch(path):
                    continue
                if _POST_PATH.fullmatch(path) or parse_story_link(url):
                    return url
                break
    except httpx.HTTPError as exc:
        raise HTTPException(503, detail="Instagram share link resolution is temporarily unavailable.") from exc

    raise HTTPException(404, detail="Instagram share link did not resolve to a post or Story.")
