"""Adapter registry."""
from app.services.drama.adapters.base import Adapter
from app.services.drama.adapters.dailymotion import DailymotionAdapter
from app.services.drama.adapters.mock import MockAdapter
from app.services.drama.adapters.rutube import RutubeAdapter
from app.services.drama.adapters.tmdb import TmdbAdapter
from app.services.drama.adapters.unverified import (
    DramaApiAdapter,
    DramaBosAdapter,
    KodikAdapter,
    MoStreamAdapter,
    MoviesNexusAdapter,
)
from app.services.drama.adapters.vk import VkVideoAdapter
from app.services.drama.adapters.youtube import YouTubeAdapter

REGISTRY: dict[str, type[Adapter]] = {a.key: a for a in (
    MockAdapter, YouTubeAdapter, TmdbAdapter, KodikAdapter, MoStreamAdapter, DramaBosAdapter, MoviesNexusAdapter,
    DramaApiAdapter, DailymotionAdapter, RutubeAdapter, VkVideoAdapter)}
