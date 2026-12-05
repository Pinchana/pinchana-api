from pydantic import BaseModel, HttpUrl, Field, model_validator
from typing import Optional, List

from .storage import set_cache_scope


class ScrapeRequest(BaseModel):
    """Client payload specifying the target URL."""
    url: HttpUrl = Field(..., description="The complete Instagram Post, Reel, or Carousel URL.")
    cache_scope: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    include_soundtrack: bool = Field(default=True, description="Include Instagram post soundtracks when available.")

    @model_validator(mode="after")
    def activate_cache_scope(self):
        # FastAPI validates the request in its own async task before invoking
        # scraper code. Scope must never bleed into the next scrape request.
        set_cache_scope(self.cache_scope)
        return self


MUSIC_PLAYLIST_PAGE_SIZE = 50


class MusicPlaylistPageRequest(ScrapeRequest):
    offset: int = Field(default=0, ge=0, le=100_000)


class MediaItem(BaseModel):
    """A single item within a carousel."""
    index: int
    media_type: str
    thumbnail_url: str
    video_url: Optional[str] = None
    duration: Optional[int] = None
    looping: bool = False


class TrackItem(BaseModel):
    """A single track within an album/playlist result."""
    index: int
    title: str
    artist: str
    audio_url: str


class SoundtrackMetadata(BaseModel):
    """Track details and the timing of the excerpt used in a post."""
    title: str | None = None
    artist: str | None = None
    audio_asset_id: str | None = None
    audio_cluster_id: str | None = None
    duration_ms: int | None = Field(default=None, ge=0)
    start_time_ms: int | None = Field(default=None, ge=0)
    clip_duration_ms: int | None = Field(default=None, gt=0)
    highlight_start_times_ms: list[int] | None = None


class ScrapeResponse(BaseModel):
    """API response with locally stored media paths."""
    shortcode: str
    caption: str
    author: str
    media_type: str
    thumbnail_url: str
    video_url: Optional[str] = None
    audio_url: Optional[str] = None
    cover_url: Optional[str] = None
    duration: Optional[int] = None
    title: Optional[str] = None
    album: Optional[str] = None
    carousel: Optional[List[MediaItem]] = None
    tracklist: Optional[List[TrackItem]] = None
