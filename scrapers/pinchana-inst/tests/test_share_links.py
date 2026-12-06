from functools import partial
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import HTTPException
from pinchana_core.storage import MediaStorage

from pinchana_inst import main
from pinchana_inst.share_links import resolve_share_link


@pytest.mark.asyncio
@pytest.mark.parametrize("share_path", ["/share/BBNYy2Wiyv", "/share/p/BALv9Ep4YH/"])
async def test_scrape_resolves_share_token_before_using_canonical_shortcode(monkeypatch, tmp_path, share_path):
    def redirect(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.path == share_path
        return httpx.Response(302, headers={"Location": "/p/DgS2iwXAiYa/"})

    monkeypatch.setattr(main, "resolve_share_link", partial(resolve_share_link, transport=httpx.MockTransport(redirect)))
    monkeypatch.setattr(main, "storage", MediaStorage(base_path=tmp_path, max_size_gb=1))
    scrape = AsyncMock(return_value=main.InstagramScrapeResponse(
        shortcode="DgS2iwXAiYa", caption="", author="author", media_type="GraphImage",
        thumbnail_url="/media/instagram/DgS2iwXAiYa/thumbnail.jpg",
    ))
    monkeypatch.setattr(main, "_process_scrape_request", scrape)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://test") as client:
        response = await client.post("/scrape", json={
            "url": f"https://www.instagram.com{share_path}", "include_soundtrack": False,
        })

    assert response.status_code == 200
    assert response.json()["shortcode"] == "DgS2iwXAiYa"
    scrape.assert_awaited_once()
    assert str(scrape.await_args.args[0].url) == "https://www.instagram.com/p/DgS2iwXAiYa/"
    assert scrape.await_args.kwargs == {"include_soundtrack": False}


@pytest.mark.asyncio
@pytest.mark.parametrize(("location", "status"), [
    ("https://instagram.com.evil.example/p/REAL/", 400),
    ("https://www.instagram.com:8443/p/REAL/", 400),
    ("/accounts/login/?next=/p/REAL/", 404),
])
async def test_share_resolution_does_not_fetch_unsupported_redirect(location, status):
    calls = []

    def redirect(request: httpx.Request) -> httpx.Response:
        calls.append(request.url)
        return httpx.Response(302, headers={"Location": location})

    url = "https://www.instagram.com/share/reel/SHARE/"
    with pytest.raises(HTTPException) as error:
        await resolve_share_link(url, transport=httpx.MockTransport(redirect))

    assert error.value.status_code == status
    assert calls == [httpx.URL(url)]
