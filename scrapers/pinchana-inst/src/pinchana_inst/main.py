"""Instagram scraper plugin — mounts as a FastAPI router."""

import asyncio
import logging
import os
import re
import time
from urllib.parse import urlsplit

from fastapi import APIRouter, FastAPI, HTTPException
from fastapi.responses import FileResponse
from pinchana_core.models import MediaItem, ScrapeRequest, ScrapeResponse
from pinchana_core.plugins import ScraperPlugin, registry
from pinchana_core.storage import MediaStorage
from pinchana_core.vpn import GluetunController, VpnRotationError
from pydantic import HttpUrl

from .age_gate import AgeGateAwareInstagramGraphScraper
from .scraper import (
    AnonymousMediaUnavailableError,
    MediaNotFoundError,
    RateLimitError,
    RestrictedMediaError,
    ScraperError,
)
from .share_links import resolve_share_link
from .socialcrawl import SocialCrawlDisabledError, SocialCrawlError, SocialCrawlResolver, StoryNotFoundError
from .soundtrack import InstagramSoundtrack, download_soundtrack
from .stories import StoryLink, parse_story_link

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

router = APIRouter()
scraper = AgeGateAwareInstagramGraphScraper()
socialcrawl = SocialCrawlResolver()
gluetun = GluetunController()
storage = MediaStorage(
    base_path=os.getenv("CACHE_PATH", "./cache"),
    max_size_gb=float(os.getenv("CACHE_MAX_SIZE_GB", "10.0")),
)
INSTAGRAM_CACHE_VERSION = 4
SOUNDTRACK_RETRY_SECONDS = 60
_AGE_RESTRICTION_RE = re.compile(r"(?:^|[\s,(])age=\d+(?:[\s,).]|$)")


class InstagramScrapeResponse(ScrapeResponse):
    music: InstagramSoundtrack | None = None


def _media_url_to_path(url: str | None):
    if not url:
        return None
    url = str(url)
    if not url.startswith("/media/"):
        return None
    path_part = url.split("?", 1)[0][len("/media/"):]
    parts = path_part.split("/", 2)
    if len(parts) < 3:
        return None
    platform, shortcode, filename = parts[0], parts[1], parts[2]
    if platform != "instagram" or not shortcode or not filename:
        return None
    return storage.base_path / shortcode / filename


def _cached_media_ready(metadata: dict, *, include_soundtrack: bool = True) -> bool:
    if not isinstance(metadata, dict):
        return False
    if metadata.get("_cache_version") != INSTAGRAM_CACHE_VERSION:
        return False
    if include_soundtrack:
        if metadata.get("_soundtrack_skipped") or metadata.get("_soundtrack_retry_after", float("inf")) <= time.time():
            return False
        if not metadata.get("music"):
            if os.getenv("INSTAGRAM_SESSION_ID", "").strip() and not metadata.get("_soundtrack_authenticated"):
                return False
            if os.getenv("HERASCRAPE_API_KEY", "").strip() and not metadata.get("_soundtrack_herascrape"):
                return False

    urls: list[str] = []
    media_keys = ("thumbnail_url", "video_url")
    if include_soundtrack:
        media_keys += ("audio_url", "cover_url")
    for key in media_keys:
        url = metadata.get(key)
        if url:
            urls.append(url)

    carousel = metadata.get("carousel") or []
    if isinstance(carousel, list):
        for item in carousel:
            if not isinstance(item, dict):
                continue
            for key in ("thumbnail_url", "video_url"):
                url = item.get(key)
                if url:
                    urls.append(url)

    if not urls:
        return False
    for url in urls:
        path = _media_url_to_path(url)
        if not path or not path.is_file() or path.stat().st_size <= 0:
            return False

    return True


def _is_explicit_age_restriction(error: RestrictedMediaError) -> bool:
    """Only allow the paid fallback for explicit first-party age-gate signals."""
    return bool(
        getattr(error, "age_restricted", False)
        or _AGE_RESTRICTION_RE.search(str(error))
    )


def extract_shortcode(url: str) -> str:
    match = re.search(r"(?:p|reels|reel|tv|share/v)/([^/?#&]+)", str(url))
    if not match:
        raise HTTPException(status_code=400, detail="Invalid Instagram URL format.")
    return match.group(1)


async def _download_and_build_response(shortcode: str, raw: dict) -> InstagramScrapeResponse:
    storage.prepare_post_dir(shortcode)
    primary = raw["primary_media"]
    carousel = raw.get("carousel_children")

    tasks = []
    if primary.get("display_url"):
        destination = storage.thumbnail_path(shortcode)
        tasks.append((
            storage.download(primary["display_url"], destination),
            not bool(primary.get("video_url")) and not carousel,
            "primary image",
            destination,
        ))
    if primary.get("video_url"):
        destination = storage.video_path(shortcode)
        tasks.append((
            storage.download(primary["video_url"], destination),
            True,
            "primary video",
            destination,
        ))

    if carousel:
        for idx, child in enumerate(carousel):
            if not isinstance(child, dict):
                logger.warning("Skipping non-dict carousel child at index %d for %s", idx, shortcode)
                continue
            if child.get("display_url"):
                destination = storage.carousel_thumbnail_path(shortcode, idx)
                tasks.append((
                    storage.download(child["display_url"], destination),
                    not bool(child.get("video_url")),
                    f"carousel item {idx} image",
                    destination,
                ))
            if child.get("video_url"):
                destination = storage.carousel_video_path(shortcode, idx)
                tasks.append((
                    storage.download(child["video_url"], destination),
                    True,
                    f"carousel item {idx} video",
                    destination,
                ))

    source_music = raw.get("music")
    downloads = [task for task, _, _, _ in tasks]
    if source_music:
        downloads.append(download_soundtrack(storage, shortcode, source_music))
    results = await asyncio.gather(*downloads, return_exceptions=True)
    music = None
    if source_music:
        soundtrack = results.pop()
        if isinstance(soundtrack, InstagramSoundtrack):
            music = soundtrack
        elif isinstance(soundtrack, Exception):
            logger.warning("Instagram soundtrack download failed for %s", shortcode, exc_info=soundtrack)
    failed_required = [
        label
        for (_, required, label, destination), result in zip(tasks, results)
        if required
        and (
            isinstance(result, Exception)
            or result is not True
            or not destination.is_file()
            or destination.stat().st_size <= 0
        )
    ]
    if failed_required:
        logger.error("Required Instagram downloads failed for %s: %s", shortcode, failed_required)
        raise HTTPException(
            status_code=503,
            detail={
                "code": "media_download_failed",
                "message": "Instagram media download failed",
            },
        )

    carousel_items = []
    if carousel:
        for idx, child in enumerate(carousel):
            if not isinstance(child, dict):
                continue
            carousel_items.append(MediaItem(
                index=idx,
                media_type=child.get("media_type", "Unknown"),
                thumbnail_url=(
                    f"/media/instagram/{shortcode}/carousel/{idx}_thumbnail.jpg"
                    if storage.carousel_thumbnail_path(shortcode, idx).exists()
                    else ""
                ),
                video_url=f"/media/instagram/{shortcode}/carousel/{idx}_video.mp4"
                if storage.carousel_video_path(shortcode, idx).exists() else None,
            ))

    response = InstagramScrapeResponse(
        shortcode=shortcode,
        caption=raw["caption"],
        author=raw["author"],
        media_type=primary["media_type"],
        thumbnail_url=f"/media/instagram/{shortcode}/thumbnail.jpg"
        if storage.thumbnail_path(shortcode).exists() else "",
        video_url=f"/media/instagram/{shortcode}/video.mp4"
        if storage.video_path(shortcode).exists() else None,
        audio_url=music.audio_url if music else None,
        cover_url=music.cover_url if music else None,
        music=music,
        carousel=carousel_items if carousel else None,
    )

    metadata = response.model_dump()
    metadata["_cache_version"] = INSTAGRAM_CACHE_VERSION
    if raw.get("story_expires_at") is not None:
        metadata["_story_expires_at"] = raw["story_expires_at"]
    metadata["_soundtrack_authenticated"] = bool(os.getenv("INSTAGRAM_SESSION_ID", "").strip())
    metadata["_soundtrack_herascrape"] = bool(os.getenv("HERASCRAPE_API_KEY", "").strip())
    if raw.get("soundtrack_skipped"):
        metadata["_soundtrack_skipped"] = True
    if (source_music and not music) or raw.get("soundtrack_lookup_failed"):
        metadata["_soundtrack_retry_after"] = time.time() + SOUNDTRACK_RETRY_SECONDS
    storage.save_metadata(shortcode, metadata)
    return response


async def _process_story_request(story: StoryLink) -> InstagramScrapeResponse:
    shortcode = story.shortcode
    cached = storage.load_metadata(shortcode)
    if (
        cached and cached.get("_story_expires_at", 0) > time.time()
        and _cached_media_ready(cached, include_soundtrack=False)
    ):
        return InstagramScrapeResponse(**cached)

    try:
        raw = await socialcrawl.resolve_story(story)
    except StoryNotFoundError as e:
        raise HTTPException(404, detail={"code": "not_found", "message": "Instagram Story is unavailable"}) from e
    except SocialCrawlDisabledError as e:
        raise HTTPException(503, detail="Instagram Stories are temporarily unavailable") from e
    except SocialCrawlError as e:
        logger.warning("Instagram Story lookup failed for %s: %s", shortcode, e)
        raise HTTPException(502, detail="Instagram Story lookup failed") from e
    return await _download_and_build_response(shortcode, raw)


async def _process_scrape_request(request: ScrapeRequest, *, include_soundtrack: bool = True):
    shortcode = extract_shortcode(str(request.url))

    if storage.is_cached(shortcode):
        cached = storage.load_metadata(shortcode)
        if cached and _cached_media_ready(cached, include_soundtrack=include_soundtrack):
            logger.info("Cache hit for %s", shortcode)
            if not include_soundtrack:
                cached.update(music=None, audio_url=None, cover_url=None)
            return InstagramScrapeResponse(**cached)
        logger.info("Cache invalid for %s, missing media; re-scraping", shortcode)

    logger.info(f"Scraping Instagram shortcode: {shortcode}")
    for attempt in range(1, 3):
        try:
            if include_soundtrack:
                raw_graph_data = await scraper.extract_media(shortcode)
            else:
                raw_graph_data = await scraper.extract_media(shortcode, include_soundtrack=False)
            raw = scraper.parse_response(raw_graph_data)
            if not include_soundtrack:
                raw.pop("music", None)
                raw["soundtrack_skipped"] = True
            return await _download_and_build_response(shortcode, raw)
        except RateLimitError as e:
            logger.warning("Attempt %d rate-limited for %s: %s", attempt, shortcode, e)
            vpn_enabled = os.getenv("VPN_ENABLED", "true").lower() in ("1", "true", "yes")
            if not vpn_enabled or attempt >= 2:
                raise HTTPException(
                    status_code=503,
                    detail={
                        "code": "rate_limited",
                        "message": "Instagram is temporarily rate limited",
                    },
                ) from e
            try:
                await gluetun.rotate_ip()
            except VpnRotationError as rotation_error:
                logger.warning("Instagram VPN rotation failed: %s", rotation_error)
                raise HTTPException(
                    status_code=503,
                    detail={
                        "code": "rate_limited",
                        "message": "Instagram is temporarily rate limited",
                    },
                ) from rotation_error
        except VpnRotationError as e:
            logger.warning("Instagram VPN rotation failed: %s", e)
            raise HTTPException(
                status_code=503,
                detail={"code": "rate_limited", "message": "Instagram is temporarily rate limited"},
            ) from e
        except RestrictedMediaError as e:
            logger.info("Instagram post %s is not accessible anonymously: %s", shortcode, e)
            if _is_explicit_age_restriction(e):
                try:
                    raw = await socialcrawl.resolve(str(request.url), shortcode)
                except SocialCrawlDisabledError:
                    logger.info("SocialCrawl age-restricted fallback is not configured")
                except SocialCrawlError as fallback_error:
                    logger.warning(
                        "SocialCrawl fallback failed for Instagram post %s: %s",
                        shortcode,
                        fallback_error,
                    )
                    raise HTTPException(
                        status_code=502,
                        detail={
                            "code": "restricted_fallback_failed",
                            "message": "Instagram restricted-media fallback failed",
                        },
                    ) from fallback_error
                else:
                    return await _download_and_build_response(shortcode, raw)

            raise HTTPException(
                status_code=403,
                detail={
                    "code": "restricted_media",
                    "message": "This Instagram post is not accessible anonymously",
                },
            ) from e
        except AnonymousMediaUnavailableError as e:
            logger.info("Instagram post %s is unavailable anonymously: %s", shortcode, e)
            raise HTTPException(
                status_code=422,
                detail={
                    "code": "anonymous_unavailable",
                    "message": "Instagram returned no public media for this post",
                },
            ) from e
        except MediaNotFoundError as e:
            raise HTTPException(
                status_code=404,
                detail={"code": "not_found", "message": "Instagram post not found"},
            ) from e
        except HTTPException:
            raise
        except ScraperError as e:
            logger.exception("Instagram extraction failed for %s: %s", shortcode, e)
            raise HTTPException(
                status_code=502,
                detail={"code": "extraction_failed", "message": "Instagram extraction failed"},
            ) from e
        except Exception as e:
            logger.exception("Unexpected Instagram extraction failure for %s: %s", shortcode, e)
            raise HTTPException(
                status_code=502,
                detail={"code": "extraction_failed", "message": "Instagram extraction failed"},
            ) from e

    raise RuntimeError("unreachable")


@router.post("/scrape", response_model=InstagramScrapeResponse)
async def process_scrape_request(request: ScrapeRequest):
    url = str(request.url)
    path = urlsplit(url).path
    # Older /share/v/ URLs carry the shortcode directly.
    if path.startswith("/share/") and not path.startswith("/share/v/"):
        url = await resolve_share_link(url)
        request = request.model_copy(update={"url": HttpUrl(url)})
    if story := parse_story_link(url):
        return await storage.singleflight(story.shortcode, lambda: _process_story_request(story))
    if path.startswith("/stories/"):
        raise HTTPException(400, detail={
            "code": "unsupported_url",
            "message": "An Instagram Story link must include its username and Story ID",
        })
    shortcode = extract_shortcode(url)
    return await storage.singleflight(
        shortcode,
        lambda: _process_scrape_request(request, include_soundtrack=request.include_soundtrack),
        variant="soundtrack" if request.include_soundtrack else "media",
    )


@router.get("/media/{platform}/{post_id}/{filename:path}")
async def serve_media(platform: str, post_id: str, filename: str):
    if platform != "instagram":
        raise HTTPException(status_code=404, detail="Invalid platform")
    if ".." in filename or filename.startswith("/"):
        raise HTTPException(status_code=404, detail="Invalid path")

    resolved = (storage.base_path / post_id / filename).resolve()
    base_resolved = storage.base_path.resolve()
    if not resolved.is_relative_to(base_resolved):
        raise HTTPException(status_code=404, detail="Invalid path")

    if not resolved.is_file():
        raise HTTPException(status_code=404, detail="File not found")

    return FileResponse(resolved)


@router.get("/health")
async def health_check():
    try:
        status = await gluetun.get_vpn_status()
        vpn_status = status.get("status", "").lower()
        if gluetun.enabled and vpn_status != "running":
            raise HTTPException(status_code=503, detail=f"VPN not running: {vpn_status}")
        return {"status": "healthy", "service": "instagram", "vpn": status}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=503, detail=f"VPN check failed: {e}")


# Register with the global plugin registry on import.


plugin = ScraperPlugin(
    name="instagram",
    router=router,
    route_patterns=["instagram.com", "instagr.am"],
    scrape_fn=process_scrape_request,
    health_fn=health_check,
    get_storage=lambda: storage,
)
registry.register(plugin)

app = FastAPI(title="Pinchana Instagram", version="0.1.0", lifespan=plugin.lifespan)
app.include_router(router)
