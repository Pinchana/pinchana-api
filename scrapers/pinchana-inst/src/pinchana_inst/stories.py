"""Direct links to individual public Instagram Stories."""

import re
from typing import NamedTuple
from urllib.parse import urlsplit


class StoryLink(NamedTuple):
    handle: str
    media_id: str

    @property
    def shortcode(self) -> str:
        return f"ig-story-{self.handle.replace('.', '-')}-{self.media_id}"


def parse_story_link(url: str) -> StoryLink | None:
    parsed = urlsplit(url)
    if parsed.hostname not in {"instagram.com", "www.instagram.com", "m.instagram.com"}:
        return None
    match = re.fullmatch(r"/stories/([A-Za-z0-9_.]{1,30})/([0-9]{1,20})/?", parsed.path)
    if match and match[1].lower() != "highlights":
        return StoryLink(match[1].lower(), match[2])
    return None
