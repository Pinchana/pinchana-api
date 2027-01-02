"""Run the worker's selectors through the pinned yt-dlp without fetching media."""

import pytest
from yt_dlp import YoutubeDL, parse_options

from worker.main import build_command


VIDEO = {"format_id": "video", "vcodec": "avc1.640028", "acodec": "none", "height": 1080}
ORIGINAL = {
    "format_id": "source", "language": "en", "language_preference": 10,
    "vcodec": "none", "acodec": "opus", "abr": 96, "ext": "webm",
}
DEFAULT = {
    "format_id": "dub", "language": "uk", "language_preference": 5,
    "format_note": "Ukrainian (default)", "vcodec": "none", "acodec": "mp4a.40.2", "abr": 192,
}


def select(formats, **settings):
    command = build_command({"url": "https://youtu.be/abcdefghijk", **settings}, None)
    args = command[command.index("yt_dlp") + 1:]
    opts = parse_options(["--ignore-config", "--simulate", "--quiet", "--no-check-formats", *args]).ydl_opts
    info = {
        "id": "abcdefghijk",
        "title": "Local selection fixture",
        "formats": [
            {"url": f"https://example.invalid/{fmt['format_id']}.mp4", **fmt}
            for fmt in formats
        ],
    }
    with YoutubeDL(opts, auto_init=False) as ydl:
        return ydl.process_ie_result(info, download=False)["format_id"]


@pytest.mark.parametrize("quality", ["audio", "1080p"])
@pytest.mark.parametrize(("language", "expected"), [
    ("original", "source"),
    ("uk", "dub"),
    ("fr", "source"),  # Unavailable dub must fall back to the original.
])
def test_language_before_codec_and_bitrate(quality, language, expected):
    selected = select(
        [VIDEO, ORIGINAL, DEFAULT], quality=quality, codec="h264",
        dubLanguage=language, preferBetterAudio=True,
    )
    assert selected == (expected if quality == "audio" else f"video+{expected}")


def test_ukrainian_can_be_the_original_and_omitted_language_defaults_to_original():
    source = {**ORIGINAL, "language": "uk"}
    dub = {**DEFAULT, "language": "en", "format_note": "English (default)"}
    assert select([source, dub], quality="audio", preferBetterAudio=True) == "source"


def test_better_audio_still_selects_the_best_original():
    better = {**ORIGINAL, "format_id": "better", "abr": 160}
    assert select([ORIGINAL, better, DEFAULT], quality="audio", preferBetterAudio=True) == "better"


def test_combined_streams_respect_language_and_height_limit():
    source = {**ORIGINAL, "vcodec": "vp9", "height": 720}
    dub = {**DEFAULT, "vcodec": "avc1", "height": 1080}
    too_large = {**source, "height": 2160, "format_id": "4k"}
    assert select([source, dub, too_large], quality="1080p") == "source"
    assert select([source, dub, too_large], quality="1080p", dubLanguage="uk") == "dub"


@pytest.mark.parametrize("settings", [{"quality": "1080p"}, {"quality": "audio", "audioFormat": "mp3"}])
def test_original_in_combined_stream_before_separate_dub(settings):
    source = {**ORIGINAL, "vcodec": "vp9", "height": 720}
    assert select([VIDEO, source, DEFAULT], **settings) == "source"


def test_manifest_labels_and_missing_metadata():
    unlabelled = {"format_id": "plain", "vcodec": "none", "acodec": "opus", "abr": 96}
    labelled = {**unlabelled, "format_note": "English (Original)"}
    dubbed = {**DEFAULT, "format_note": "Ukrainian (auto-dubbed) (default)"}
    assert select([labelled, DEFAULT], quality="audio", codec="h264") == "plain"
    assert select([unlabelled, dubbed], quality="audio", codec="h264") == "plain"
    assert select([unlabelled], quality="audio") == "plain"
    assert select([dubbed], quality="audio") == "dub"


def test_explicit_regional_language_does_not_match_descriptive_audio():
    regional = {**DEFAULT, "language": "en-GB", "format_note": "English (UK)"}
    described = {**regional, "format_id": "ad", "language": "en-GB-desc", "abr": 256}
    assert select([ORIGINAL, regional, described], quality="audio", dubLanguage="en-GB", preferBetterAudio=True) == "dub"
