"""Extract and cache the soundtrack attached to an Instagram post."""

import asyncio
import logging
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import quote, urlsplit

import httpx
from pinchana_core.models import SoundtrackMetadata
from pinchana_core.storage import MediaStorage

logger = logging.getLogger(__name__)


class InstagramSoundtrack(SoundtrackMetadata):
    audio_url: str
    cover_url: str | None = None
    duration_seconds: int | None = None


async def fetch_herascrape_soundtrack(shortcode: str, api_key: str) -> InstagramSoundtrack | None:
    async with httpx.AsyncClient(timeout=10.0, follow_redirects=False) as client:
        response = await client.get(
            f"https://api.herascrape.com/posts/{quote(shortcode, safe='')}",
            headers={"X-API-Key": api_key, "Accept": "application/json"},
        )
    response.raise_for_status()
    payload = response.json()
    media = payload.get("data") if isinstance(payload, dict) and payload.get("status") == "success" else None
    if not isinstance(media, dict) or (media.get("code") or media.get("shortcode")) != shortcode:
        raise ValueError("herascrape response is missing the requested Instagram post")
    return extract_soundtrack(media)


def _cdn_url(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        url = urlsplit(value)
    except ValueError:
        return None
    host = url.hostname or ""
    if (
        url.scheme == "https"
        and url.netloc.lower() == host
        and any(host == domain or host.endswith(f".{domain}") for domain in ("cdninstagram.com", "fbcdn.net"))
    ):
        return value
    return None


def _text(value: object) -> str | None:
    return value.strip() or None if isinstance(value, str) else None


def _id(value: object) -> str | None:
    return str(value) if type(value) is int else _text(value)


def _milliseconds(value: object) -> int | None:
    if isinstance(value, str) and value.isascii() and value.isdecimal() and len(value) <= 15:
        value = int(value)
    return value if type(value) is int and value >= 0 else None


def has_licensed_soundtrack(media: dict) -> bool:
    metadata = media.get("music_metadata")
    if not isinstance(metadata, dict):
        return False
    if metadata.get("audio_type") == "licensed_music":
        return True
    info = metadata.get("music_info")
    asset = info.get("music_asset_info") if isinstance(info, dict) else None
    if not isinstance(asset, dict):
        return False
    identifier = _id(asset.get("audio_asset_id")) or _id(asset.get("id"))
    return bool(
        _text(asset.get("title"))
        or (identifier and identifier.isdecimal() and identifier.lstrip("0"))
    )


def extract_soundtrack(media: dict) -> InstagramSoundtrack | None:
    metadata = media.get("music_metadata")
    info = metadata.get("music_info") if isinstance(metadata, dict) else None
    asset = info.get("music_asset_info") if isinstance(info, dict) else None
    if not isinstance(asset, dict) or not (audio_url := _cdn_url(asset.get("progressive_download_url"))):
        return None

    consumption = info.get("music_consumption_info")
    if not isinstance(consumption, dict):
        consumption = {}
    highlights = asset.get("highlight_start_times_in_ms")
    return InstagramSoundtrack(
        audio_url=audio_url,
        cover_url=_cdn_url(asset.get("cover_artwork_uri")),
        title=_text(asset.get("title")),
        artist=_text(asset.get("display_artist")) or _text(consumption.get("display_artist")),
        audio_asset_id=_id(asset.get("audio_asset_id")) or _id(asset.get("id")),
        audio_cluster_id=_id(asset.get("audio_cluster_id")),
        duration_ms=_milliseconds(asset.get("duration_in_ms")),
        start_time_ms=_milliseconds(consumption.get("audio_asset_start_time_in_ms")),
        clip_duration_ms=_milliseconds(consumption.get("overlap_duration_in_ms")) or None,
        highlight_start_times_ms=[
            milliseconds for value in highlights if (milliseconds := _milliseconds(value)) is not None
        ] if isinstance(highlights, list) else None,
    )


async def _write_audio(
    source: Path, destination: Path, *, start_ms: int | None, duration_ms: int | None,
) -> bool:
    args = [
        "ffmpeg", "-nostdin", "-v", "error", "-y", "-abort_on", "empty_output",
        "-protocol_whitelist", "file", "-format_whitelist", "mov,mp3,aac",
    ]
    trim = start_ms is not None and duration_ms is not None
    if trim:
        args += ["-ss", f"{start_ms / 1000:.3f}"]
    args += ["-i", str(source), "-map", "0:a:0", "-map_metadata", "-1"]
    if trim:
        args += ["-t", f"{duration_ms / 1000:.3f}"]
    args += ["-c:a", "aac", "-b:a", "128k", str(destination)]

    process = await asyncio.create_subprocess_exec(
        *args, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        await asyncio.wait_for(process.wait(), timeout=30)
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
    return process.returncode == 0 and destination.is_file() and destination.stat().st_size > 0


async def download_soundtrack(
    storage: MediaStorage, shortcode: str, music: InstagramSoundtrack,
) -> InstagramSoundtrack | None:
    post_dir = storage.base_path / shortcode
    audio = post_dir / "soundtrack.m4a"

    try:
        with TemporaryDirectory(prefix=".soundtrack-", dir=post_dir) as work_dir:
            source = Path(work_dir) / "source"
            temporary = Path(work_dir) / audio.name
            if not await storage.download(music.audio_url, source):
                return None
            if not await _write_audio(
                source, temporary, start_ms=music.start_time_ms, duration_ms=music.clip_duration_ms,
            ):
                logger.warning("Instagram soundtrack conversion failed for %s", shortcode)
                return None
            temporary.replace(audio)
    except (OSError, TimeoutError):
        logger.warning("Could not cache Instagram soundtrack for %s", shortcode, exc_info=True)
        return None

    media_prefix = f"/media/instagram/{shortcode}"
    cover = storage.cover_path(shortcode)
    cover_url = None
    if music.cover_url and await storage.download(music.cover_url, cover):
        if cover.is_file() and cover.stat().st_size > 0:
            cover_url = f"{media_prefix}/{cover.name}"
    duration_ms = music.duration_ms
    if music.start_time_ms is not None and music.clip_duration_ms is not None:
        duration_ms = music.clip_duration_ms
    return music.model_copy(update={
        "audio_url": f"{media_prefix}/{audio.name}",
        "cover_url": cover_url,
        "duration_seconds": (duration_ms + 999) // 1000 if duration_ms else None,
    })
