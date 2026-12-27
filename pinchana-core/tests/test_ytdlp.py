from io import BytesIO
from pathlib import Path

import pytest
from yt_dlp import YoutubeDL
from yt_dlp.networking import Response
from yt_dlp.networking.exceptions import HTTPError

from pinchana_core.music import MusicDownloader
from pinchana_core.ytdlp import ManagedYoutubeDL


def test_downloader_closes_responses_even_when_the_error_is_retained(monkeypatch):
    success = Response(BytesIO(b"ok"), "https://example.com/video", {})
    denied = Response(BytesIO(b"denied"), "https://example.com/video", {}, status=403)

    def urlopen(self, request):
        if request == "denied":
            raise HTTPError(denied)
        return success

    monkeypatch.setattr(YoutubeDL, "urlopen", urlopen)
    with ManagedYoutubeDL({"quiet": True}) as downloader:
        assert downloader.urlopen("ok") is success
        with pytest.raises(HTTPError) as error:
            downloader.urlopen("denied")
        assert error.value.response.read(1) == b"d"
        assert not success.closed and not denied.closed

    assert success.closed and error.value.response.closed


@pytest.mark.parametrize("fail", [False, True])
def test_music_uses_private_cookie_copy_until_downloader_closes(tmp_path, monkeypatch, fail):
    source = tmp_path / "operator.txt"
    original = "# Netscape HTTP Cookie File\n"
    source.write_text(original)
    source.chmod(0o400)
    monkeypatch.setenv("YTDLP_COOKIE_TMP_DIR", str(tmp_path))
    opts = {"quiet": True, "cookiefile": str(source)}
    copies = []

    def extract(self, target, download):
        cookie = Path(self.params["cookiefile"])
        assert cookie != source
        assert cookie.read_text() == original
        assert cookie.stat().st_mode & 0o777 == 0o600
        copies.append(cookie)
        if fail:
            raise RuntimeError("extraction failed")
        return {"id": "test"}

    monkeypatch.setattr(ManagedYoutubeDL, "extract_info", extract)
    if fail:
        with pytest.raises(RuntimeError, match="extraction failed"):
            MusicDownloader._run_ytdlp("test", opts)
    else:
        assert MusicDownloader._run_ytdlp("test", opts)["id"] == "test"
    assert not copies[0].parent.exists()
    assert opts["cookiefile"] == str(source)
    assert source.read_text() == original


def test_music_anonymous_attempt_ignores_operator_cookies(tmp_path, monkeypatch):
    cookie = tmp_path / "cookies.txt"
    cookie.write_text("# Netscape HTTP Cookie File\n")
    monkeypatch.setenv("YTDLP_COOKIE_FILE", str(cookie))

    def extract(self, target, download):
        assert self.params.get("cookiefile") is None
        return {"id": "test"}

    monkeypatch.setattr(ManagedYoutubeDL, "extract_info", extract)
    MusicDownloader._run_ytdlp("test", {"quiet": True})


def test_cookie_save_error_still_closes_request_handlers(monkeypatch):
    def fail_save(self):
        raise OSError("cookie write failed")

    monkeypatch.setattr(YoutubeDL, "save_cookies", fail_save)
    with pytest.raises(OSError, match="cookie write failed"):
        with ManagedYoutubeDL({"quiet": True}) as downloader:
            director = downloader._request_director
            assert director.handlers
    assert not director.handlers
    assert "_request_director" not in vars(downloader)
