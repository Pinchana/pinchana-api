# Pinchana Instagram

This FastAPI module extracts public Instagram posts and Reels through Instagram's anonymous first-party web surfaces. It downloads images, videos, ordered carousels, and attached post soundtracks into the shared Pinchana cache.

## Processing flow

1. Validate and normalize the submitted Instagram URL.
2. Fetch the canonical post document with browser-compatible navigation headers and extract its embedded Relay media payload.
3. If the initial document has no media, discover the current persisted operation from `expectedPreloaders`; scan referenced Relay bundles only when that metadata is absent.
4. Classify Instagram's HTTP-200 internal 404 and explicit route restrictions before treating an empty anonymous surface as ambiguous.
5. Rotate the Gluetun connection and retry within the bounded policy only after request-level `401`, `403`, `429`, or timeout evidence.
6. When soundtrack lookup is enabled, reuse available audio for public photo posts and all-photo carousels. Look up missing audio through herascrape when configured, or through Instagram's web media-info endpoint. A configured Instagram session is tried before herascrape. Skip standalone videos, Reels, and carousels containing a video. When the start and duration are available, FFmpeg extracts the excerpt to an M4A file.
7. Download media and store it under `/app/cache/instagram/{shortcode}` in containers.

Deleted posts return `not_found`; explicit route gates return `restricted_media`; anonymous misses without decisive evidence return `anonymous_unavailable`. The latter deliberately does not guess whether a post is private, login-only, expired, or otherwise unavailable.

## API

- `POST /scrape` accepts `{"url":"https://www.instagram.com/p/SHORTCODE/"}`.
- `GET /health` reports module and VPN readiness.

External clients should use the gateway's authenticated `POST /v1/scrape` route.

When a soundtrack is available, the gateway returns an audio asset with role `soundtrack` alongside the post media. Track identifiers and timing in milliseconds are available in `data.music`. The standalone scraper returns the download path as `audio_url` and the track details as `music`. Pass `"include_soundtrack": false` in a scrape request to skip soundtrack lookups and return only the visual media.

## Configuration

| Variable | Default | Purpose |
| --- | --- | --- |
| `CACHE_PATH` | `./cache` | Base media cache path |
| `CACHE_MAX_SIZE_GB` | `10.0` | Maximum cache size before oldest-post eviction |
| `GLUETUN_CONTROL_URL` | `http://localhost:8000` | Private Gluetun control endpoint |
| `INSTAGRAM_SESSION_ID` | Unset | Optional server-side Instagram `sessionid` cookie for the soundtrack lookup after the post is confirmed public |
| `HERASCRAPE_API_KEY` | Unset | Optional herascrape key for soundtrack retrieval on public photo posts and all-photo carousels. An uncached lookup can use one billable request when Instagram leaves out the audio URL, including posts without music |

## Development and validation

```sh
uv sync --frozen
uv run uvicorn pinchana_inst.main:app --host 0.0.0.0 --port 8082 --reload
```

```sh
uv run pytest -q
PINCHANA_INST_LIVE=1 uv run pytest -q
```

Live tests contact Instagram and are opt-in. Install FFmpeg for local soundtrack downloads. Build the image from the parent repository so `pinchana-core` is available:

```sh
docker build --file scrapers/pinchana-inst/Dockerfile --tag pinchana-inst:local .
```
