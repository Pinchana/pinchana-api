import asyncio

import pytest

from pinchana_core.storage import MediaStorage


@pytest.mark.asyncio
async def test_singleflight_shares_one_operation(tmp_path):
    storage = MediaStorage(tmp_path)
    calls = 0

    async def operation():
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.01)
        return "ready"

    results = await asyncio.gather(
        *(storage.singleflight("instagram:post", operation) for _ in range(8))
    )

    assert results == ["ready"] * 8
    assert calls == 1


def test_metadata_is_replaced_atomically(tmp_path):
    storage = MediaStorage(tmp_path)
    storage.save_metadata("post", {"version": 1})
    storage.save_metadata("post", {"version": 2})

    assert storage.load_metadata("post") == {"version": 2}
    assert list((tmp_path / "post").glob("*.tmp")) == []


@pytest.mark.asyncio
async def test_singleflight_serializes_different_variants(tmp_path):
    storage = MediaStorage(tmp_path)
    media_started = asyncio.Event()
    finish_media = asyncio.Event()

    async def media_only():
        media_started.set()
        await finish_media.wait()
        return "media"

    async def with_soundtrack():
        assert finish_media.is_set()
        return "soundtrack"

    media = asyncio.create_task(storage.singleflight("post", media_only, variant="media"))
    await media_started.wait()
    soundtrack = asyncio.create_task(storage.singleflight("post", with_soundtrack, variant="soundtrack"))
    await asyncio.sleep(0)
    assert not soundtrack.done()
    finish_media.set()
    assert await asyncio.gather(media, soundtrack) == ["media", "soundtrack"]
