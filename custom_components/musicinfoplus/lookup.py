"""Fetch artist and track info from TheAudioDB, Last.fm, MusicBrainz and Wikipedia."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
import json
import logging
import re
import time
from typing import Any
from urllib.parse import quote, unquote
import unicodedata

import aiohttp

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from .const import DEFAULT_AUDIODB_KEY, DOMAIN, VERSION

_LOGGER = logging.getLogger(__name__)

USER_AGENT = f"MusicInfoPlus/{VERSION} ( https://github.com/wayj84/musicinfoplus )"
CACHE_TTL = 7 * 24 * 3600  # 7 days
MISS_TTL = 6 * 3600  # retry "not found" after 6 hours
CACHE_MAX = 3000
TIMEOUT = aiohttp.ClientTimeout(total=6)

JUNK_TAGS = re.compile(
    r"^(seen live|favou?rites?|my favou?rites?|love|loved|awesome|beautiful|cool|good|great|"
    r"amazing|best|spotify|under \d+ listeners|albums i own|\d{2,4}s?)$",
    re.I,
)


# --------------------------------------------------------------------------
# Name helpers
# --------------------------------------------------------------------------


def norm(value: Any) -> str:
    """Lower-case, strip accents, a leading 'the', and punctuation."""
    s = unicodedata.normalize("NFKD", str(value or "").lower())
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = re.sub(r"^the\s+", "", s)
    return re.sub(r"[^a-z0-9]+", "", s)


def clean_title(title: str | None) -> str:
    """Strip '(feat. X)', '- 2011 Remaster', '(Live)' etc."""
    t = str(title or "")
    t = re.sub(r"\s*[(\[](?:feat\.?|ft\.?|featuring|with)\s[^)\]]*[)\]]", "", t, flags=re.I)
    t = re.sub(
        r"\s*[(\[][^)\]]*(?:remaster|remix|version|edit|live|mono|stereo|deluxe|bonus)[^)\]]*[)\]]",
        "",
        t,
        flags=re.I,
    )
    t = re.sub(
        r"\s+-\s+[^-]*(?:remaster|version|edit|live|mono|stereo|deluxe|bonus|mix)[^-]*$",
        "",
        t,
        flags=re.I,
    )
    return t.strip()


def artist_candidates(artist: str | None) -> list[str]:
    """'A feat. B' -> ['A feat. B', 'A']. 'Simon & Garfunkel' is tried whole first."""
    full = str(artist or "").strip()
    if not full:
        return []
    out = [full]
    primary = re.split(
        r"\s+(?:feat\.?|ft\.?|featuring|with|x|vs\.?)\s+|\s*[,;/]\s*", full, flags=re.I
    )[0].strip()
    if primary and primary not in out:
        out.append(primary)
    first_of_amp = re.split(r"\s+&\s+", primary)[0].strip()
    if first_of_amp and first_of_amp not in out:
        out.append(first_of_amp)
    return out


def merge_genres(lists: list[list[str] | None], exclude: list[str]) -> list[str]:
    seen = {norm(x) for x in exclude}
    out: list[str] = []
    for lst in lists:
        for raw in lst or []:
            g = str(raw or "").strip()
            if not g or JUNK_TAGS.match(g):
                continue
            k = norm(g)
            if not k or k in seen:
                continue
            seen.add(k)
            out.append(re.sub(r"\b\w", lambda m: m.group(0).upper(), g))
    return out


def strip_html(s: Any) -> str:
    s = str(s or "")
    s = re.sub(r"<a\b[^>]*>Read more on Last\.fm</a>\.?", "", s, flags=re.I)
    s = re.sub(r"<[^>]+>", "", s)
    return s.replace("&quot;", '"').replace("&amp;", "&").replace("&#39;", "'").strip()


YT_ID = re.compile(r"(?:youtube\.com/(?:watch\?(?:.*&)?v=|embed/|shorts/|v/)|youtu\.be/)([A-Za-z0-9_-]{11})")


def youtube_id(url: Any) -> str:
    """Video ID from any YouTube link, or ''."""
    m = YT_ID.search(str(url or ""))
    return m.group(1) if m else ""


def safe_url(u: Any) -> str:
    u = str(u or "").strip()
    return u if re.match(r"^https?://", u, re.I) else ""


# --------------------------------------------------------------------------
# Shared, persistent cache (one for all players)
# --------------------------------------------------------------------------


class SharedCache:
    """Small key/value cache saved to .storage so restarts don't refetch everything."""

    def __init__(self, hass: HomeAssistant) -> None:
        self._store: Store[dict[str, Any]] = Store(hass, 1, f"{DOMAIN}.cache")
        self._data: dict[str, dict[str, Any]] = {}
        self._inflight: dict[str, asyncio.Future] = {}

    async def async_load(self) -> None:
        try:
            data = await self._store.async_load() or {}
        except Exception:  # noqa: BLE001 - a corrupt cache should never block setup
            _LOGGER.warning("MusicInfoPlus cache could not be read; starting fresh")
            data = {}
        now = time.time()
        self._data = {k: v for k, v in data.items() if not self._expired(v, now)}

    @staticmethod
    def _expired(entry: dict[str, Any], now: float) -> bool:
        ttl = MISS_TTL if entry.get("v") is None else CACHE_TTL
        return now - entry.get("t", 0) > ttl

    def get(self, key: str) -> tuple[bool, Any]:
        entry = self._data.get(key)
        if entry is None or self._expired(entry, time.time()):
            return False, None
        return True, entry["v"]

    def set(self, key: str, value: Any) -> None:
        self._data[key] = {"t": time.time(), "v": value}
        if len(self._data) > CACHE_MAX:
            for k, _ in sorted(self._data.items(), key=lambda kv: kv[1]["t"])[: len(self._data) - CACHE_MAX]:
                del self._data[k]
        self._store.async_delay_save(lambda: self._data, 30)

    def clear(self) -> None:
        self._data = {}
        self._store.async_delay_save(lambda: self._data, 1)

    async def cached(self, key: str, fn: Callable[[], Awaitable[Any]]) -> Any:
        hit, value = self.get(key)
        if hit:
            return value
        if key in self._inflight:
            return await asyncio.shield(self._inflight[key])
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self._inflight[key] = fut
        try:
            value = await fn()
            self.set(key, value)
        except (aiohttp.ClientError, TimeoutError, ValueError) as err:
            # network problems are not cached, so they're retried next time
            _LOGGER.debug("Lookup %s failed: %s", key, err)
            value = None
        except Exception:  # noqa: BLE001 - unexpected data from a source shouldn't break the lookup
            _LOGGER.exception("Unexpected error looking up %s", key)
            value = None
        finally:
            self._inflight.pop(key, None)
        if not fut.done():
            fut.set_result(value)
        return value


LRC_TIME = re.compile(r"\[(\d+):(\d+(?:[.:]\d+)?)\]")


def parse_lrc(lrc: str) -> list[dict[str, Any]]:
    """'[01:02.50] words' -> [{'time': 62.5, 'text': 'words'}], sorted by time."""
    out = []
    for raw in (lrc or "").splitlines():
        stamps = LRC_TIME.findall(raw)
        if not stamps:
            continue
        text = LRC_TIME.sub("", raw).strip()
        for mins, secs in stamps:
            out.append({"time": round(int(mins) * 60 + float(secs.replace(":", ".")), 2), "text": text})
    out.sort(key=lambda x: x["time"])
    return out


def _video_fields(artist: str, title: str, video: dict | None) -> dict[str, Any]:
    vid = (video or {}).get("video_id") or ""
    search = (
        "https://www.youtube.com/results?search_query=" + quote(f"{artist} {title} official music video")
        if artist and title
        else ""
    )
    return {
        "music_video_id": vid,
        "music_video_url": f"https://www.youtube.com/watch?v={vid}" if vid else "",
        "music_video_embed_url": f"https://www.youtube.com/embed/{vid}" if vid else "",
        "music_video_thumbnail": f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg" if vid else "",
        "music_video_title": (video or {}).get("title") or "",
        "music_video_channel": (video or {}).get("channel") or "",
        "music_video_source": (video or {}).get("source") or "",
        "music_video_search_url": search,
    }


def _best_lyrics(results: list[dict], artist: str, duration: int | None) -> dict | None:
    """Pick the search result that best matches the artist and length."""
    def score(r: dict) -> tuple:
        same_artist = norm(r.get("artistName")) == norm(artist)
        off = abs((r.get("duration") or 0) - duration) if duration else 0
        return (not same_artist, off > 3, not r.get("syncedLyrics"), off)

    usable = [r for r in results if r.get("syncedLyrics") or r.get("plainLyrics") or r.get("instrumental")]
    if duration:
        usable = [r for r in usable if abs((r.get("duration") or 0) - duration) <= 10]
    return min(usable, key=score) if usable else None


# --------------------------------------------------------------------------
# Lookup
# --------------------------------------------------------------------------


async def _none() -> None:
    return None

_MB_LOCK = asyncio.Lock()
_MB_LAST = [0.0]


class MusicLookup:
    """Looks up one artist/track using the configured keys."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        cache: SharedCache,
        lastfm_key: str | None,
        audiodb_key: str | None,
        youtube_key: str | None = None,
    ) -> None:
        self._session = session
        self._cache = cache
        self._lfm_key = (lastfm_key or "").strip()
        self._adb_key = (audiodb_key or "").strip() or DEFAULT_AUDIODB_KEY
        self._yt_key = (youtube_key or "").strip()

    async def _json(self, url: str, headers: dict[str, str] | None = None) -> Any:
        async with self._session.get(
            url, timeout=TIMEOUT, headers={"User-Agent": USER_AGENT, "Accept": "application/json", **(headers or {})}
        ) as resp:
            if resp.status == 404:
                return None
            resp.raise_for_status()
            text = await resp.text()
            if not text.strip():
                return None
            return json.loads(text)

    async def _text_head(self, url: str, max_bytes: int = 300_000) -> str:
        """The first part of a text document (podcast feeds can be many MB)."""
        async with self._session.get(url, timeout=TIMEOUT, headers={"User-Agent": USER_AGENT}) as resp:
            if resp.status == 404:
                return ""
            resp.raise_for_status()
            data = await resp.content.read(max_bytes)
            return data.decode(getattr(resp, "charset", None) or "utf-8", errors="replace")

    # ---------------- TheAudioDB ----------------

    def _adb(self, path: str) -> str:
        return f"https://www.theaudiodb.com/api/v1/json/{quote(self._adb_key, safe='')}/{path}"

    async def audiodb_artist(self, name: str) -> dict | None:
        async def fetch() -> dict | None:
            d = await self._json(self._adb(f"search.php?s={quote(name)}"))
            a = next((x for x in (d or {}).get("artists") or [] if norm(x.get("strArtist")) == norm(name)), None)
            if not a:
                return None
            site = a.get("strWebsite") or ""
            if site and not re.match(r"^https?:", site, re.I):
                site = f"https://{site}"
            pick = lambda *keys: [u for u in (safe_url(a.get(k)) for k in keys) if u]  # noqa: E731
            return {
                "name": a.get("strArtist"),
                "mbid": a.get("strMusicBrainzID") or "",
                "bio": a.get("strBiographyEN") or "",
                "genres": [g for g in (a.get("strGenre"), a.get("strStyle")) if g],
                "mood": a.get("strMood") or "",
                "formed": a.get("intFormedYear") or a.get("intBornYear") or "",
                "disbanded": a.get("strDisbanded") or a.get("intDiedYear") or "",
                "country": a.get("strCountry") or "",
                "label": a.get("strLabel") or "",
                "website": safe_url(site),
                "thumb": safe_url(a.get("strArtistThumb")),
                "logo": safe_url(a.get("strArtistLogo")),
                "fanart": pick("strArtistFanart", "strArtistFanart2", "strArtistFanart3", "strArtistFanart4"),
                "extra": pick("strArtistWideThumb", "strArtistCutout", "strArtistClearart"),
                "banner": safe_url(a.get("strArtistBanner")),
            }

        return await self._cache.cached(f"adb:artist:{norm(name)}", fetch)

    async def audiodb_track(self, artist: str, title: str) -> dict | None:
        async def fetch() -> dict | None:
            d = await self._json(self._adb(f"searchtrack.php?s={quote(artist)}&t={quote(title)}"))
            t = ((d or {}).get("track") or [None])[0]
            if not t:
                return None
            return {
                "genres": [g for g in (t.get("strGenre"), t.get("strStyle")) if g],
                "mood": t.get("strMood") or "",
                "theme": t.get("strTheme") or "",
                "description": t.get("strDescriptionEN") or "",
                "album": t.get("strAlbum") or "",
                "thumb": safe_url(t.get("strTrackThumb")),
                "video_id": youtube_id(t.get("strMusicVid")),
            }

        return await self._cache.cached(f"adb:track:{norm(artist)}:{norm(title)}", fetch)

    # ---------------- Last.fm ----------------

    async def _lastfm(self, method: str, **params: str) -> dict | None:
        qs = "&".join(
            f"{k}={quote(str(v))}"
            for k, v in {"method": method, "api_key": self._lfm_key, "format": "json", "autocorrect": 1, **params}.items()
        )
        d = await self._json(f"https://ws.audioscrobbler.com/2.0/?{qs}")
        if not d or d.get("error"):
            return None
        return d

    async def lastfm_artist(self, name: str) -> dict | None:
        if not self._lfm_key:
            return None

        async def fetch() -> dict | None:
            a = ((await self._lastfm("artist.getinfo", artist=name)) or {}).get("artist")
            if not a:
                return None
            return {
                "name": a.get("name"),
                "url": safe_url(a.get("url")),
                "bio": strip_html((a.get("bio") or {}).get("content") or (a.get("bio") or {}).get("summary")),
                "tags": [t.get("name") for t in ((a.get("tags") or {}).get("tag") or [])],
                "similar": [
                    {"name": s.get("name"), "url": safe_url(s.get("url"))}
                    for s in ((a.get("similar") or {}).get("artist") or [])
                ],
                "listeners": int((a.get("stats") or {}).get("listeners") or 0),
            }

        return await self._cache.cached(f"lfm:artist:{norm(name)}", fetch)

    async def lastfm_track(self, artist: str, title: str) -> dict | None:
        if not self._lfm_key:
            return None

        async def fetch() -> dict | None:
            t = ((await self._lastfm("track.getinfo", artist=artist, track=title)) or {}).get("track")
            if not t:
                return None
            return {
                "url": safe_url(t.get("url")),
                "tags": [x.get("name") for x in ((t.get("toptags") or {}).get("tag") or [])],
                "album": (t.get("album") or {}).get("title") or "",
                "description": strip_html((t.get("wiki") or {}).get("summary")),
                "listeners": int(t.get("listeners") or 0),
                "playcount": int(t.get("playcount") or 0),
            }

        return await self._cache.cached(f"lfm:track:{norm(artist)}:{norm(title)}", fetch)

    async def check_lastfm_key(self) -> bool:
        """True if the key works (or no key given). Raises on network errors."""
        if not self._lfm_key:
            return True
        d = await self._json(
            "https://ws.audioscrobbler.com/2.0/?method=artist.getinfo&artist=Cher"
            f"&api_key={quote(self._lfm_key)}&format=json"
        )
        return bool(d) and d.get("error") not in (10, 26)

    # ---------------- MusicBrainz + Wikipedia ----------------

    async def _mb(self, url: str) -> Any:
        async with _MB_LOCK:  # MusicBrainz asks for at most 1 request a second
            wait = _MB_LAST[0] + 1.1 - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
            try:
                return await self._json(url)
            finally:
                _MB_LAST[0] = time.monotonic()

    async def musicbrainz_artist(self, name: str, mbid: str | None) -> dict | None:
        async def fetch() -> dict | None:
            artist_id = mbid
            if not artist_id:
                q = quote(f'artist:"{name.replace(chr(34), "")}"')
                s = await self._mb(f"https://musicbrainz.org/ws/2/artist?query={q}&fmt=json&limit=3")
                hit = next(
                    (a for a in (s or {}).get("artists") or [] if a.get("score", 0) >= 90 and norm(a.get("name")) == norm(name)),
                    None,
                )
                if not hit:
                    return None
                artist_id = hit["id"]
            a = await self._mb(f"https://musicbrainz.org/ws/2/artist/{quote(artist_id)}?inc=genres+tags+url-rels&fmt=json")
            if not a:
                return None
            rels = a.get("relations") or []

            def rel(kind: str) -> str:
                return next((((r.get("url") or {}).get("resource") or "") for r in rels if r.get("type") == kind), "")

            by_count = lambda items: [x["name"] for x in sorted(items or [], key=lambda x: -(x.get("count") or 0))]  # noqa: E731
            life = a.get("life-span") or {}
            return {
                "mbid": artist_id,
                "genres": by_count(a.get("genres")),
                "tags": by_count(a.get("tags")),
                "country": (a.get("area") or {}).get("name") or a.get("country") or "",
                "begin": life.get("begin") or "",
                "ended": (life.get("end") or "yes") if life.get("ended") else "",
                "wikipedia": rel("wikipedia"),
                "wikidata": rel("wikidata"),
                "website": rel("official homepage"),
            }

        return await self._cache.cached(f"mb:artist:{mbid or norm(name)}", fetch)

    async def wikipedia_summary(self, mb: dict | None) -> dict | None:
        if not mb:
            return None

        async def fetch() -> dict | None:
            lang, title = "en", ""
            m = re.match(r"^https?://([a-z-]+)\.wikipedia\.org/wiki/(.+)$", mb.get("wikipedia") or "", re.I)
            if m:
                lang, title = m.group(1), unquote(m.group(2))
            elif mb.get("wikidata"):
                q = mb["wikidata"].rstrip("/").split("/")[-1]
                d = await self._json(
                    "https://www.wikidata.org/w/api.php?action=wbgetentities"
                    f"&ids={quote(q)}&props=sitelinks&sitefilter=enwiki&format=json"
                )
                title = ((((d or {}).get("entities") or {}).get(q) or {}).get("sitelinks") or {}).get("enwiki", {}).get("title", "")
            if not title:
                return None
            s = await self._json(
                f"https://{lang}.wikipedia.org/api/rest_v1/page/summary/{quote(title.replace(' ', '_'), safe='')}"
            )
            if not s or s.get("type") == "disambiguation":
                return None
            return {
                "extract": s.get("extract") or "",
                "image": safe_url((s.get("originalimage") or {}).get("source") or (s.get("thumbnail") or {}).get("source")),
                "url": safe_url(((s.get("content_urls") or {}).get("desktop") or {}).get("page")),
            }

        return await self._cache.cached(f"wiki:{mb['mbid']}", fetch)

    # ---------------- YouTube ----------------

    async def youtube_video(self, artist: str, title: str) -> dict | None:
        if not self._yt_key:
            return None

        async def fetch() -> dict | None:
            q = quote(f"{artist} {title} official music video")
            d = await self._json(
                "https://www.googleapis.com/youtube/v3/search?part=snippet&type=video&maxResults=5"
                f"&videoCategoryId=10&q={q}&key={quote(self._yt_key)}"
            )
            items = (d or {}).get("items") or []
            if not items:
                return None

            def score(item: dict) -> tuple:
                sn = item.get("snippet") or {}
                t, ch = norm(sn.get("title")), norm(sn.get("channelTitle"))
                official = "officialmusicvideo" in t or "officialvideo" in t
                by_artist = norm(artist) in ch or ch.endswith("vevo")
                has_title = norm(title) in t
                return (not has_title, not (official or by_artist), not by_artist)

            best = min(items, key=score)
            sn = best.get("snippet") or {}
            return {
                "video_id": (best.get("id") or {}).get("videoId") or "",
                "title": strip_html(sn.get("title")),
                "channel": sn.get("channelTitle") or "",
            }

        return await self._cache.cached(f"yt:{norm(artist)}:{norm(title)}", fetch)

    async def check_youtube_key(self) -> bool:
        """True if the key works (or no key given). Uses a 1-unit call, not a search."""
        if not self._yt_key:
            return True
        async with self._session.get(
            f"https://www.googleapis.com/youtube/v3/videoCategories?part=id&regionCode=US&key={quote(self._yt_key)}",
            timeout=TIMEOUT,
        ) as resp:
            if resp.status in (400, 403):
                return False
            resp.raise_for_status()
            return True

    # ---------------- Lyrics (LRCLIB) ----------------

    async def lyrics(self, artist: str, title: str, album: str | None, duration: float | None) -> dict | None:
        dur = int(round(duration)) if duration and 0 < duration <= 3600 else None

        async def fetch() -> dict | None:
            rec = None
            if dur:
                qs = f"artist_name={quote(artist)}&track_name={quote(title)}&duration={dur}"
                if album:
                    qs += f"&album_name={quote(album)}"
                rec = await self._json(f"https://lrclib.net/api/get?{qs}")
            if not rec:
                results = await self._json(
                    f"https://lrclib.net/api/search?track_name={quote(title)}&artist_name={quote(artist)}"
                )
                rec = _best_lyrics(results or [], artist, dur)
            if not rec:
                return None
            synced = rec.get("syncedLyrics") or ""
            lines = parse_lrc(synced)
            plain = rec.get("plainLyrics") or "\n".join(x["text"] for x in lines)
            return {
                "instrumental": bool(rec.get("instrumental")),
                "plain": plain,
                "synced": synced,
                "lines": lines,
                "id": rec.get("id"),
            }

        return await self._cache.cached(f"lrc:{norm(artist)}:{norm(title)}:{dur or 0}", fetch)

    # ---------------- Everything together ----------------

    async def lookup(
        self,
        artist_raw: str,
        title_raw: str,
        on_partial: Callable[[dict[str, Any]], None] | None = None,
        album: str | None = None,
        duration: float | None = None,
        with_lyrics: bool = True,
    ) -> dict[str, Any]:
        """Look everything up. If the slow sources are needed, on_partial gets the
        fast results first so they can be shown straight away."""
        title = clean_title(title_raw)
        candidates = artist_candidates(artist_raw)
        artist_name = candidates[0] if candidates else ""

        # Lyrics only depend on what the player says, so fetch them alongside everything else.
        lyrics_task = (
            asyncio.ensure_future(self.lyrics(candidates[0], title, album, duration))
            if with_lyrics and artist_name and title
            else None
        )
        lyrics: dict | None = None

        # Ask for the first artist name and its track all at once; most of the
        # time that first name is the right one.
        first = await asyncio.gather(
            self.audiodb_artist(artist_name),
            self.lastfm_artist(artist_name),
            self.audiodb_track(artist_name, title) if title else _none(),
            self.lastfm_track(artist_name, title) if title else _none(),
        ) if artist_name else (None, None, None, None)
        adb, lfm_a, adb_t, lfm_t = first

        if not adb:
            # Prefer the first name TheAudioDB knows (it has the photos); otherwise the
            # first one Last.fm knows, then give TheAudioDB Last.fm's corrected spelling.
            lfm_first: tuple[str, dict] | None = (artist_name, lfm_a) if lfm_a else None
            found = None
            for cand in candidates[1:]:
                a, l = await asyncio.gather(self.audiodb_artist(cand), self.lastfm_artist(cand))
                if l and not lfm_first:
                    lfm_first = (cand, l)
                if a:
                    found = (cand, a, l)
                    break
            if found:
                artist_name, adb, lfm_a = found
            elif lfm_first:
                lfm_a = lfm_first[1]
                corrected = lfm_a.get("name") or lfm_first[0]
                adb = await self.audiodb_artist(corrected) if norm(corrected) != norm(lfm_first[0]) else None
                artist_name = corrected
            if artist_name != candidates[0] and title:
                adb_t, lfm_t = await asyncio.gather(
                    self.audiodb_track(artist_name, title), self.lastfm_track(artist_name, title)
                )

        video: dict | None = None
        if title and artist_name:
            if (adb_t or {}).get("video_id"):
                video = {"video_id": adb_t["video_id"], "title": "", "channel": "", "source": "TheAudioDB"}
            else:
                video = await self.youtube_video((adb or {}).get("name") or artist_name, title)
                if video and video.get("video_id"):
                    video = {**video, "source": "YouTube"}
                else:
                    video = None

        mb = wiki = None
        need_bio = not (adb or {}).get("bio") and not (lfm_a or {}).get("bio")
        need_photo = not (adb or {}).get("thumb") and not (adb or {}).get("fanart")
        need_genre = not (adb or {}).get("genres") and not (lfm_a or {}).get("tags")
        if artist_name and (need_bio or need_photo or need_genre):
            if on_partial:
                if lyrics_task and lyrics_task.done():
                    lyrics = lyrics_task.result()
                on_partial(
                    self._assemble(artist_raw, artist_name, title, adb, lfm_a, adb_t, lfm_t, None, None, lyrics, video)
                )
            mb = await self.musicbrainz_artist(
                (adb or {}).get("name") or (lfm_a or {}).get("name") or artist_name, (adb or {}).get("mbid")
            )
            if mb and (need_bio or need_photo):
                wiki = await self.wikipedia_summary(mb)

        if lyrics_task:
            lyrics = await lyrics_task
        return self._assemble(artist_raw, artist_name, title, adb, lfm_a, adb_t, lfm_t, mb, wiki, lyrics, video)

    @staticmethod
    def _assemble(
        artist_raw: str,
        artist_name: str,
        title: str,
        adb: dict | None,
        lfm_a: dict | None,
        adb_t: dict | None,
        lfm_t: dict | None,
        mb: dict | None,
        wiki: dict | None,
        lyrics: dict | None = None,
        video: dict | None = None,
    ) -> dict[str, Any]:
        adb, lfm_a, adb_t, lfm_t, mb, wiki = (x or {} for x in (adb, lfm_a, adb_t, lfm_t, mb, wiki))
        name = adb.get("name") or lfm_a.get("name") or artist_name

        if adb.get("bio"):
            bio, bio_source, bio_url = adb["bio"], "TheAudioDB", ""
        elif lfm_a.get("bio"):
            bio, bio_source, bio_url = lfm_a["bio"], "Last.fm", lfm_a.get("url", "")
        elif wiki.get("extract"):
            bio, bio_source, bio_url = wiki["extract"], "Wikipedia", wiki.get("url", "")
        else:
            bio, bio_source, bio_url = "", "", ""

        photos = [adb.get("thumb"), *adb.get("fanart", []), *adb.get("extra", []), wiki.get("image")]
        photos = list(dict.fromkeys(p for p in photos if p))
        exclude = [name, artist_raw]
        ended = adb.get("disbanded") or ("yes" if mb.get("ended") == "yes" else (mb.get("ended") or "")[:4])

        return {
            "artist": name,
            "artist_photo": adb.get("thumb") or wiki.get("image") or "",
            "artist_background": (adb.get("fanart") or [""])[0] or (adb.get("extra") or [""])[0] or "",
            "artist_logo": adb.get("logo") or "",
            "artist_banner": adb.get("banner") or "",
            "artist_photos": photos,
            "genres": merge_genres(
                [adb.get("genres"), mb.get("genres"), (lfm_a.get("tags") or [])[:6], (mb.get("tags") or [])[:4]], exclude
            )[:8],
            "mood": adb.get("mood") or "",
            "formed": str(adb.get("formed") or (mb.get("begin") or "")[:4]),
            "ended": str(ended or ""),
            "country": adb.get("country") or mb.get("country") or "",
            "label": adb.get("label") or "",
            "website": safe_url(adb.get("website") or mb.get("website")),
            "wikipedia_url": wiki.get("url", ""),
            "lastfm_url": lfm_a.get("url", ""),
            "listeners": lfm_a.get("listeners") or 0,
            "similar_artists": (lfm_a.get("similar") or [])[:8],
            "bio": bio,
            "bio_source": bio_source,
            "bio_url": safe_url(bio_url),
            "track": title,
            "track_genres": merge_genres([adb_t.get("genres"), (lfm_t.get("tags") or [])[:6]], exclude)[:6],
            "track_mood": adb_t.get("mood") or "",
            "track_theme": adb_t.get("theme") or "",
            "track_description": adb_t.get("description") or lfm_t.get("description") or "",
            "album": adb_t.get("album") or lfm_t.get("album") or "",
            "track_listeners": lfm_t.get("listeners") or 0,
            "track_playcount": lfm_t.get("playcount") or 0,
            "track_lastfm_url": lfm_t.get("url", ""),
            "lyrics": (lyrics or {}).get("plain", ""),
            "lyrics_synced": (lyrics or {}).get("synced", ""),
            "lyrics_lines": (lyrics or {}).get("lines", []),
            "lyrics_instrumental": bool((lyrics or {}).get("instrumental")),
            "lyrics_found": lyrics is not None,
            **_video_fields(name, title, video),
        }
