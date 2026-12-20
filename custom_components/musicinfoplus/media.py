"""Podcasts, TV, movies and YouTube: work out what's playing and look it up.

Everything is returned in the same shape as the music lookup, so the same
entities work for every kind of media:

    artist             -> podcast / show / movie / channel name
    artist_photo       -> podcast cover / poster / channel picture
    artist_background  -> backdrop / video thumbnail
    track              -> episode / movie / video title
    bio                -> description of the podcast / show / movie / channel
    track_description  -> description of the episode / video, or a movie's tagline
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field, replace
import html
import re
from typing import Any
from urllib.parse import quote

from homeassistant.core import State

from .const import IDLE_STATES
from .lookup import MusicLookup, norm, safe_url, strip_html, youtube_id

TMDB_IMG = "https://image.tmdb.org/t/p/"

KINDS = ["music", "podcast", "tv", "movie", "youtube", "video"]


# --------------------------------------------------------------------------
# What's playing
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class MediaKey:
    """Identifies one thing a player is playing. Only the identifying fields compare."""

    kind: str
    title: str
    artist: str = ""
    series: str = ""
    season: int | None = None
    episode: int | None = None
    content_id: str = ""
    raw_title: str = field(default="", compare=False)  # the title exactly as the player gave it
    alt_series: str = field(default="", compare=False)  # another field that might be the show
    guessed: bool = field(default=False, compare=False)  # TV is only a guess; fall back to video
    album: str = field(default="", compare=False)
    duration: float | None = field(default=None, compare=False)
    app: str = field(default="", compare=False)


def _int(v: Any) -> int | None:
    try:
        return int(str(v).strip())
    except (TypeError, ValueError):
        return None


# Apps, matched by their name or their Android package name. Order matters: music
# apps whose names overlap with video ones (Plexamp, YouTube Music, Amazon Music) come first.
APPS: list[tuple[re.Pattern[str], str, str]] = [
    (re.compile(p, re.I), name, kind)
    for p, name, kind in [
        (r"plexamp", "Plexamp", "music"),
        (r"youtube ?music|apps\.youtube\.music", "YouTube Music", "music"),
        (r"amazon ?music|amazon\.mp3", "Amazon Music", "music"),
        (r"spotify", "Spotify", "music"),
        (r"apple ?music|^music$", "Apple Music", "music"),
        (r"tidal|deezer|soundcloud|qobuz|pandora|bandcamp|audible", "", "music"),
        (r"pocket ?casts|shiftyjelly", "Pocket Casts", "podcast"),
        (r"overcast", "Overcast", "podcast"),
        (r"castbox|castro|podbean|antennapod|player ?fm|podcast ?addict|podcast", "", "podcast"),
        (r"youtube|tizentube|smarttube|liskovsoft|newpipe|invidious|grayjay", "YouTube", "youtube"),
        (r"netflix", "Netflix", "video"),
        (r"disney", "Disney+", "video"),
        (r"prime ?video|amazon ?video|amazonvideo|aiv", "Prime Video", "video"),
        (r"\bstan\b", "Stan", "video"),
        (r"binge|streamotion\.ares", "Binge", "video"),
        (r"kayo|streamotion\.kayo", "Kayo", "video"),
        (r"foxtel", "Foxtel", "video"),
        (r"apple ?tv|appletv|\batve\b|^tv$|com\.apple\.tv", "Apple TV", "video"),
        (r"\bmax\b|\bhbo|com\.wbd", "Max", "video"),
        (r"paramount|com\.cbs", "Paramount+", "video"),
        (r"hulu", "Hulu", "video"),
        (r"peacock", "Peacock", "video"),
        (r"iview|net\.abc", "ABC iview", "video"),
        (r"\bsbs\b", "SBS On Demand", "video"),
        (r"9 ?now|ninenow", "9Now", "video"),
        (r"7 ?plus|sevenplus|au\.com\.seven", "7plus", "video"),
        (r"10 ?play|tenplay|network ?10", "10 Play", "video"),
        (r"britbox", "BritBox", "video"),
        (r"crunchyroll", "Crunchyroll", "video"),
        (r"dropout", "Dropout", "video"),
        (r"stremio", "Stremio", "video"),
        (r"plex", "Plex", "video"),
        (r"infuse|firecore", "Infuse", "video"),
        (r"jellyfin", "Jellyfin", "video"),
        (r"\bemby", "Emby", "video"),
        (r"kodi|xbmc", "Kodi", "video"),
        (r"\bvlc\b|videolan", "VLC", "video"),
        (r"tubi", "Tubi", "video"),
        (r"mubi", "MUBI", "video"),
        (r"shudder", "Shudder", "video"),
        (r"acorn", "Acorn TV", "video"),
        (r"hayu", "hayu", "video"),
        (r"docplay", "DocPlay", "video"),
        (r"kanopy", "Kanopy", "video"),
        (r"beamafilm", "Beamafilm", "video"),
        (r"pluto", "Pluto TV", "video"),
        (r"curiosity", "CuriosityStream", "video"),
        (r"nebula", "Nebula", "video"),
        (r"skyshowtime|now ?tv|itvx|bbc ?iplayer|channel ?4|crave|\bcbc\b", "", "video"),
    ]
]


def app_info(app: str) -> tuple[str, str]:
    """(display name, 'music' | 'podcast' | 'youtube' | 'video' | '') for a player's app name."""
    for pattern, name, kind in APPS:
        if pattern.search(app or ""):
            return name or app, kind
    return app, ""


# Season and episode, in the ways apps write them:
# "S1:E1", "S01E01", "S1 E1", "S1 • E1", "1x01", "Season 1, Episode 1", "Season 1 Ep. 1"
EPISODE = re.compile(
    r"\b(?:S(?:eason)?\s*(?P<s>\d{1,2})\s*[:,.•·|/-]?\s*E(?:p(?:isode)?)?\.?\s*(?P<e>\d{1,3})"
    r"|(?P<s3>\d{1,2})x(?P<e3>\d{2,3})"
    r"|Season\s+(?P<s2>\d{1,2})\W{0,3}\s*Ep(?:isode)?\.?\s*(?P<e2>\d{1,3}))\b",
    re.I,
)
SEPARATORS = " \t-–—:|·•,"
QUOTES = "\"'“”‘’«»"


def _clean_part(text: str) -> str:
    return text.strip(SEPARATORS).strip().strip(QUOTES).strip(SEPARATORS).strip()


def _strip_app(text: str, *apps: str) -> str:
    """'Netflix - Show', 'Show | Netflix' or 'Show (Netflix)' -> 'Show'."""
    t = (text or "").strip()
    for app in {a for a in apps if a}:
        a = re.escape(app)
        t = re.sub(rf"^{a}\s*[-–—:|·•]\s*", "", t, flags=re.I)
        t = re.sub(rf"\s*(?:[-–—|·•]\s*{a}|\({a}\))$", "", t, flags=re.I)
    return t.strip()


def _episode(text: str) -> tuple[str, int, int, str] | None:
    """(text before, season, episode, text after) if text has a season and episode in it."""
    m = EPISODE.search(text or "")
    if not m:
        return None
    s = _int(m.group("s") or m.group("s2") or m.group("s3"))
    e = _int(m.group("e") or m.group("e2") or m.group("e3"))
    return _clean_part(text[: m.start()]), s, e, _clean_part(text[m.end():])


def _streaming(
    title: str, artist: str, album: str, raw_app: str, app: str, common: dict[str, Any]
) -> MediaKey | None:
    """Work out a show or movie from whatever a streaming app reports."""
    t = _strip_app(title, raw_app, app)
    ar = _strip_app(artist, raw_app, app)
    al = _strip_app(album, raw_app, app)
    if not t or t.lower() in (raw_app.lower(), app.lower()):
        return None

    # Season and episode in the title: "Show - S02E05 - Name"
    ep = _episode(t)
    if ep and ep[0]:
        return MediaKey("tv", ep[3], artist, ep[0], ep[1], ep[2], raw_title=title, **common)

    # ...or in the album or artist: Netflix puts "S1:E1 “Name”" in the album.
    for field_text, other in ((al, ar), (ar, al)):
        ep = _episode(field_text)
        if not ep:
            continue
        before, season, number, after = ep
        if before:  # "Show: S1:E1 Name"
            series, name = before, after or (t if norm(t) != norm(before) else "")
        else:  # the title is usually the show; if not, the other field may be
            series, name = t, after
        alt = other if other and norm(other) not in (norm(series), norm(name)) else ""
        return MediaKey("tv", name, artist, series, season, number, raw_title=title, alt_series=alt, **common)

    # No episode details. An artist that isn't the title is often the show.
    if ar and norm(ar) != norm(t):
        return MediaKey("tv", t, artist, ar, raw_title=title, guessed=True, **common)
    return MediaKey("video", t, artist, raw_title=title, **common)


def detect(state: State | None) -> MediaKey | None:
    """Work out what kind of media is playing, or None if there's nothing to look up."""
    if state is None or state.state in IDLE_STATES:
        return None
    a = state.attributes
    title = str(a.get("media_title") or "").strip()
    artist = str(a.get("media_artist") or a.get("media_album_artist") or "").strip()
    series = str(a.get("media_series_title") or "").strip()
    ctype = str(a.get("media_content_type") or "").lower()
    raw_app = str(a.get("app_name") or a.get("app_id") or "").strip()
    app, app_kind = app_info(raw_app)
    cid = str(a.get("media_content_id") or "").strip()
    album = str(a.get("media_album_name") or "").strip()
    duration = a.get("media_duration") if isinstance(a.get("media_duration"), (int, float)) else None
    common = {"album": album, "duration": duration, "app": app}
    proper_video = ctype in ("tvshow", "episode", "season", "movie")

    # The player says it's a podcast, or it's a podcast app
    if ctype == "podcast" or (app_kind == "podcast" and not proper_video):
        return MediaKey("podcast", title, artist, **common) if title else None

    # The player gives proper TV details (Kodi, Plex, Jellyfin, Apple TV...)
    if series or ctype in ("tvshow", "episode", "season"):
        if not (series or title):
            return None
        return MediaKey(
            "tv", title, artist, series or title, _int(a.get("media_season")), _int(a.get("media_episode")), **common
        )
    if ctype == "movie":
        return MediaKey("movie", title, artist, **common) if title else None

    # YouTube apps (but not YouTube Music)
    if app_kind == "youtube":
        vid = youtube_id(cid) or (cid if re.fullmatch(r"[A-Za-z0-9_-]{11}", cid) else "")
        t = _strip_app(title, raw_app, app)
        if not (t or vid) or t.lower() == "youtube":
            return None
        return MediaKey("youtube", t, artist, content_id=vid, raw_title=title, **common)

    # Streaming video apps, whatever content type they claim (some say "music")
    if app_kind == "video" or ctype in ("video", "url") or (
        app_kind != "music" and ctype not in ("music", "track", "album", "playlist", "") and not artist
    ):
        if ctype == "channel":
            return None
        return _streaming(title, artist, album, raw_app, app, common)

    if artist and title:
        return MediaKey("music", title, artist, **common)
    return None


PODCAST_EXTRAS = re.compile(
    r"\s*[(\[][^)\]]*(?:ad[\s-]?free|bonus|premium|patreon|private|subscri|members?|plus|early access)[^)\]]*[)\]]",
    re.I,
)
PRIVATE_FEED = re.compile(r"\s+[—–-]\s+(?:private|exclusive|subscriber|premium)\b.*$", re.I)


def clean_podcast_name(name: str) -> str:
    """'Show (AD-FREE+BONUS EPS) — Private to someone' -> 'Show'."""
    n = PRIVATE_FEED.sub("", name or "")
    n = PODCAST_EXTRAS.sub("", n)
    return re.sub(r"\s{2,}", " ", n).strip(" -–—")


# --------------------------------------------------------------------------
# Result shape
# --------------------------------------------------------------------------


def blank(kind: str) -> dict[str, Any]:
    """Every field the entities read, empty."""
    return {
        "media_kind": kind,
        "artist": "",
        "artist_photo": "",
        "artist_background": "",
        "artist_logo": "",
        "artist_banner": "",
        "artist_photos": [],
        "genres": [],
        "mood": "",
        "formed": "",
        "ended": "",
        "country": "",
        "label": "",
        "website": "",
        "wikipedia_url": "",
        "lastfm_url": "",
        "listeners": 0,
        "similar_artists": [],
        "bio": "",
        "bio_source": "",
        "bio_url": "",
        "track": "",
        "track_genres": [],
        "track_mood": "",
        "track_theme": "",
        "track_description": "",
        "album": "",
        "track_listeners": 0,
        "track_playcount": 0,
        "track_lastfm_url": "",
        "lyrics": "",
        "lyrics_synced": "",
        "lyrics_lines": [],
        "lyrics_instrumental": False,
        "lyrics_found": False,
        "music_video_id": "",
        "music_video_url": "",
        "music_video_embed_url": "",
        "music_video_thumbnail": "",
        "music_video_title": "",
        "music_video_channel": "",
        "music_video_source": "",
        "music_video_search_url": "",
        # extra fields for podcasts, TV, movies and video
        "season": None,
        "episode": None,
        "air_date": "",
        "runtime": None,
        "rating": None,
        "cast": [],
        "director": "",
        "tagline": "",
        "imdb_url": "",
        "tmdb_url": "",
        "tvmaze_url": "",
        "apple_podcasts_url": "",
        "feed_url": "",
        "views": None,
        "app": "",
    }


def _video(r: dict[str, Any], vid: str, title: str = "", channel: str = "", source: str = "") -> None:
    if not vid:
        return
    r.update(
        {
            "music_video_id": vid,
            "music_video_url": f"https://www.youtube.com/watch?v={vid}",
            "music_video_embed_url": f"https://www.youtube.com/embed/{vid}",
            "music_video_thumbnail": f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg",
            "music_video_title": title,
            "music_video_channel": channel,
            "music_video_source": source,
        }
    )


def _search_link(r: dict[str, Any], query: str) -> None:
    r["music_video_search_url"] = "https://www.youtube.com/results?search_query=" + quote(query)


def _year(date: Any) -> str:
    m = re.match(r"(\d{4})", str(date or ""))
    return m.group(1) if m else ""


def _uniq(items: list[str]) -> list[str]:
    return list(dict.fromkeys(i for i in items if i))


CDATA = re.compile(r"<!\[CDATA\[(.*?)\]\]>", re.S)


def _xml_text(s: str) -> str:
    s = CDATA.sub(lambda m: m.group(1), s or "")
    return strip_html(html.unescape(s))


# --------------------------------------------------------------------------
# Lookups
# --------------------------------------------------------------------------


class MediaLookup:
    """Looks up non-music media. Shares the music lookup's cache and HTTP session."""

    def __init__(self, music: MusicLookup, tmdb_key: str | None, country: str | None) -> None:
        self.music = music
        self._cache = music._cache  # noqa: SLF001
        self._json = music._json  # noqa: SLF001
        self._tmdb_key = (tmdb_key or "").strip()
        self._country = (country or "US").upper()

    async def lookup(
        self,
        key: MediaKey,
        on_partial: Callable[[dict[str, Any]], None] | None = None,
        **music_kwargs: Any,
    ) -> dict[str, Any]:
        if key.kind == "podcast":
            r = await self.podcast(key)
            if r is None and key.artist:
                # Some players say "podcast" for everything; it might be music after all.
                as_music = (lambda p: on_partial({**p, "media_kind": "music"})) if on_partial else None
                music = await self.music.lookup(key.artist, key.title, as_music, **music_kwargs)
                return {**blank("music"), **music}
            return r or self._minimal(key)
        if key.kind == "tv":
            r = await self.tv(key)
            if r is None and key.alt_series:
                # The title wasn't the show; maybe the other field is, and the title is the episode.
                r = await self.tv(replace(key, series=key.alt_series, title=key.title or key.series))
            if r is None and key.guessed:
                as_video = replace(key, kind="video", series="")
                return await self.video(as_video) or self._minimal(as_video)
            return r or self._minimal(key)
        if key.kind == "movie":
            return await self.movie(key) or self._minimal(key)
        if key.kind == "youtube":
            return await self.youtube(key)
        if key.kind == "video":
            return await self.video(key) or self._minimal(key)
        return self._minimal(key)

    @staticmethod
    def _minimal(key: MediaKey) -> dict[str, Any]:
        """What the player itself told us, when nothing more was found."""
        r = blank(key.kind)
        if key.kind in ("movie", "video"):
            r["artist"] = key.title
        else:
            r["artist"] = key.series or (clean_podcast_name(key.artist) if key.kind == "podcast" else key.artist) or key.title
        r["track"] = key.title
        r["season"], r["episode"] = key.season, key.episode
        if key.kind in ("tv", "movie", "video"):
            _search_link(r, f"{key.series or key.title} trailer")
        elif key.kind == "youtube":
            _search_link(r, f"{key.title} {key.artist}".strip())
        return r

    # ---------------- Podcasts (Apple Podcasts search + the podcast's feed) ----------------

    async def podcast(self, key: MediaKey) -> dict[str, Any] | None:
        name = clean_podcast_name(key.artist) or clean_podcast_name(key.album)
        if not name:
            return None
        show = await self._podcast_show(name)
        if not show:
            return None
        ep, feed = await asyncio.gather(self._podcast_episode(show, key.title), self._podcast_feed(show, key.title))

        r = blank("podcast")
        cover = safe_url(show.get("artworkUrl600") or show.get("artworkUrl100"))
        ep_art = safe_url((ep or {}).get("artworkUrl600") or (ep or {}).get("artworkUrl160"))
        r.update(
            {
                "artist": show.get("collectionName") or name,
                "artist_photo": cover,
                "artist_background": ep_art if ep_art and ep_art != cover else cover,
                "artist_photos": _uniq([cover, ep_art, feed.get("image", "")]),
                "genres": [g for g in show.get("genres") or [] if g.lower() != "podcasts"][:6],
                "country": show.get("country") or "",
                "label": show.get("artistName") or "",
                "website": safe_url(feed.get("link")),
                "apple_podcasts_url": safe_url(show.get("collectionViewUrl")),
                "feed_url": safe_url(show.get("feedUrl")),
                "bio": feed.get("description", ""),
                "bio_source": "Podcast feed" if feed.get("description") else "",
                "bio_url": safe_url(show.get("collectionViewUrl")),
                "track": (ep or {}).get("trackName") or key.title,
                "track_description": strip_html((ep or {}).get("description")) or feed.get("episode_description", ""),
                "album": show.get("collectionName") or name,
                "air_date": ((ep or {}).get("releaseDate") or "")[:10],
                "runtime": round(ep["trackTimeMillis"] / 60000) if (ep or {}).get("trackTimeMillis") else (
                    round(key.duration / 60) if key.duration else None
                ),
                "track_lastfm_url": safe_url((ep or {}).get("trackViewUrl")),
                "listeners": 0,
            }
        )
        return r

    async def _podcast_show(self, name: str) -> dict | None:
        async def fetch() -> dict | None:
            d = await self._json(
                f"https://itunes.apple.com/search?media=podcast&entity=podcast&limit=10"
                f"&country={self._country}&term={quote(name)}"
            )
            results = (d or {}).get("results") or []
            want = norm(name)
            exact = [x for x in results if norm(x.get("collectionName")) == want]
            close = [x for x in results if want and (want in norm(x.get("collectionName")) or norm(x.get("collectionName")) in want)]
            return (exact or close or [None])[0]

        return await self._cache.cached(f"pod:show:{self._country}:{norm(name)}", fetch)

    async def _podcast_episode(self, show: dict, title: str) -> dict | None:
        async def fetch() -> dict | None:
            d = await self._json(
                f"https://itunes.apple.com/search?media=podcast&entity=podcastEpisode&limit=25"
                f"&country={self._country}&term={quote(title)}"
            )
            want = norm(title)
            eps = [
                x
                for x in (d or {}).get("results") or []
                if x.get("collectionId") == show.get("collectionId")
                or norm(x.get("collectionName")) == norm(show.get("collectionName"))
            ]
            return next((x for x in eps if norm(x.get("trackName")) == want), eps[0] if eps else None)

        return await self._cache.cached(f"pod:ep:{show.get('collectionId')}:{norm(title)}", fetch)

    async def _podcast_feed(self, show: dict, title: str) -> dict[str, str]:
        """Show description (and the episode's, if recent) from the start of the RSS feed."""
        url = safe_url(show.get("feedUrl"))
        if not url:
            return {}

        async def fetch() -> dict[str, Any]:
            xml = await self.music._text_head(url)  # noqa: SLF001
            if not xml:
                return {}
            head = xml.split("<item", 1)[0]

            def tag(src: str, name: str) -> str:
                m = re.search(rf"<{name}\b[^>]*>(.*?)</{name}>", src, re.S | re.I)
                return _xml_text(m.group(1)) if m else ""

            img = re.search(r'<itunes:image\b[^>]*href="([^"]+)"', head, re.I)
            items = []
            for raw in re.findall(r"<item\b.*?</item>", xml, re.S | re.I)[:60]:
                items.append(
                    {
                        "title": tag(raw, "title"),
                        "description": tag(raw, "description") or tag(raw, "itunes:summary"),
                    }
                )
            return {
                "description": tag(head, "description") or tag(head, "itunes:summary"),
                "link": tag(head, "link"),
                "image": img.group(1) if img else "",
                "items": items,
            }

        feed = await self._cache.cached(f"pod:feed:{show.get('collectionId')}", fetch) or {}
        ep = next((i for i in feed.get("items") or [] if norm(i["title"]) == norm(title)), None)
        return {
            "description": feed.get("description", ""),
            "link": feed.get("link", ""),
            "image": safe_url(feed.get("image")),
            "episode_description": (ep or {}).get("description", ""),
        }

    # ---------------- TMDB (optional key) ----------------

    async def _tmdb(self, path: str, **params: Any) -> Any:
        if not self._tmdb_key:
            return None
        headers = None
        qs = "&".join(f"{k}={quote(str(v))}" for k, v in params.items() if v not in (None, ""))
        if self._tmdb_key.startswith("eyJ"):  # v4 read access token
            headers = {"Authorization": f"Bearer {self._tmdb_key}"}
        else:
            qs = f"api_key={quote(self._tmdb_key)}&{qs}"
        return await self._json(f"https://api.themoviedb.org/3/{path}?{qs}", headers)

    async def check_tmdb_key(self) -> bool:
        if not self._tmdb_key:
            return True
        try:
            return bool(await self._tmdb("configuration"))
        except Exception as err:  # noqa: BLE001
            if getattr(err, "status", None) in (401, 403):
                return False
            raise

    @staticmethod
    def _tmdb_common(r: dict[str, Any], d: dict[str, Any], kind: str) -> None:
        img = lambda p, size: f"{TMDB_IMG}{size}{p}" if p else ""  # noqa: E731
        images = d.get("images") or {}
        backdrops = [img(b.get("file_path"), "w1280") for b in (images.get("backdrops") or [])[:6]]
        logos = [x for x in images.get("logos") or [] if (x.get("iso_639_1") in ("en", None))]
        poster = img(d.get("poster_path"), "w780")
        backdrop = img(d.get("backdrop_path"), "w1280")
        trailer = next(
            (
                v
                for v in sorted(
                    (d.get("videos") or {}).get("results") or [],
                    key=lambda v: (v.get("type") != "Trailer", not v.get("official")),
                )
                if v.get("site") == "YouTube" and v.get("type") in ("Trailer", "Teaser")
            ),
            None,
        )
        credits = d.get("credits") or d.get("aggregate_credits") or {}
        ext = d.get("external_ids") or {}
        imdb = ext.get("imdb_id") or d.get("imdb_id")
        r.update(
            {
                "artist_photo": poster or backdrop,
                "artist_background": backdrop or poster,
                "artist_logo": img(logos[0].get("file_path"), "w500") if logos else "",
                "artist_photos": _uniq([poster, backdrop, *backdrops]),
                "genres": [g.get("name") for g in d.get("genres") or []][:6],
                "website": safe_url(d.get("homepage")),
                "bio": d.get("overview") or "",
                "bio_source": "TMDB" if d.get("overview") else "",
                "bio_url": f"https://www.themoviedb.org/{kind}/{d.get('id')}",
                "tmdb_url": f"https://www.themoviedb.org/{kind}/{d.get('id')}",
                "imdb_url": f"https://www.imdb.com/title/{imdb}/" if imdb else "",
                "rating": round(d["vote_average"], 1) if d.get("vote_average") else None,
                "cast": [c.get("name") for c in (credits.get("cast") or [])[:8] if c.get("name")],
                "similar_artists": [
                    {
                        "name": x.get("title") or x.get("name"),
                        "url": f"https://www.themoviedb.org/{kind}/{x.get('id')}",
                    }
                    for x in ((d.get("recommendations") or {}).get("results") or [])[:8]
                ],
                "tagline": d.get("tagline") or "",
            }
        )
        if trailer:
            _video(r, trailer.get("key", ""), trailer.get("name", ""), "", "TMDB")

    async def _tmdb_search(self, kind: str, query: str, year: str = "") -> dict | None:
        params = {"query": query, "include_adult": "false"}
        if year:
            params["year" if kind == "movie" else "first_air_date_year"] = year
        d = await self._tmdb(f"search/{kind}", **params)
        results = (d or {}).get("results") or []
        want = norm(query)
        exact = [x for x in results if norm(x.get("title") or x.get("name")) == want]
        return (exact or results or [None])[0]

    # ---------------- Movies ----------------

    async def movie(self, key: MediaKey) -> dict[str, Any] | None:
        title, year = key.title, ""
        m = re.match(r"^(.*?)\s*\((\d{4})\)\s*$", title)
        if m:
            title, year = m.group(1), m.group(2)

        async def fetch() -> dict | None:
            if self._tmdb_key:
                hit = await self._tmdb_search("movie", title, year)
                if hit:
                    return await self._tmdb(
                        f"movie/{hit['id']}",
                        append_to_response="images,videos,recommendations,credits,external_ids",
                        include_image_language="en,null",
                    )
            return None

        d = await self._cache.cached(f"tmdb:movie:{norm(title)}:{year}", fetch)
        r = blank("movie")
        r.update({"artist": title, "track": title})
        if d:
            self._tmdb_common(r, d, "movie")
            crew = (d.get("credits") or {}).get("crew") or []
            countries = d.get("production_countries") or []
            companies = d.get("production_companies") or []
            r.update(
                {
                    "artist": d.get("title") or title,
                    "track": d.get("title") or title,
                    "formed": _year(d.get("release_date")),
                    "air_date": d.get("release_date") or "",
                    "runtime": d.get("runtime") or None,
                    "country": countries[0].get("name", "") if countries else "",
                    "label": companies[0].get("name", "") if companies else "",
                    "director": next((c.get("name") for c in crew if c.get("job") == "Director"), ""),
                    "track_description": d.get("tagline") or "",
                }
            )
        else:
            wiki = await self._wikipedia(f"{title} {year} film".strip(), ("film", "movie"))
            if not wiki:
                return None
            r.update(wiki)
        if not r["music_video_id"]:
            _search_link(r, f"{r['artist']} {r['formed']} trailer".replace("  ", " "))
        return r

    async def _wikipedia(self, query: str, must: tuple[str, ...]) -> dict[str, Any] | None:
        async def fetch() -> dict | None:
            s = await self._json(
                "https://en.wikipedia.org/w/api.php?action=query&list=search&format=json&srlimit=3"
                f"&srsearch={quote(query)}"
            )
            for hit in ((s or {}).get("query") or {}).get("search") or []:
                summ = await self._json(
                    "https://en.wikipedia.org/api/rest_v1/page/summary/" + quote(hit["title"].replace(" ", "_"), safe="")
                )
                desc = f"{(summ or {}).get('description', '')} {(summ or {}).get('extract', '')[:200]}".lower()
                if summ and summ.get("type") != "disambiguation" and any(w in desc for w in must):
                    return {
                        "bio": summ.get("extract") or "",
                        "bio_source": "Wikipedia",
                        "bio_url": safe_url(((summ.get("content_urls") or {}).get("desktop") or {}).get("page")),
                        "wikipedia_url": safe_url(((summ.get("content_urls") or {}).get("desktop") or {}).get("page")),
                        "artist_photo": safe_url((summ.get("originalimage") or {}).get("source")),
                        "artist_photos": _uniq([safe_url((summ.get("originalimage") or {}).get("source"))]),
                    }
            return None

        return await self._cache.cached(f"wiki:q:{norm(query)}", fetch)

    # ---------------- TV ----------------

    async def tv(self, key: MediaKey) -> dict[str, Any] | None:
        series = key.series or key.title
        r = blank("tv")
        r.update({"artist": series, "track": key.title if key.series else "", "season": key.season, "episode": key.episode})
        if key.season is not None:
            r["album"] = f"Season {key.season}"
        found = False

        if self._tmdb_key:
            async def fetch_show() -> dict | None:
                hit = await self._tmdb_search("tv", series)
                name = norm((hit or {}).get("name"))
                if not hit or not (name == norm(series) or (len(name) > 3 and (name in norm(series) or norm(series) in name))):
                    return None
                return await self._tmdb(
                    f"tv/{hit['id']}",
                    append_to_response="images,videos,recommendations,aggregate_credits,external_ids",
                    include_image_language="en,null",
                )

            d = await self._cache.cached(f"tmdb:tv:{norm(series)}", fetch_show)
            if d:
                found = True
                self._tmdb_common(r, d, "tv")
                nets = d.get("networks") or []
                r.update(
                    {
                        "artist": d.get("name") or series,
                        "formed": _year(d.get("first_air_date")),
                        "ended": _year(d.get("last_air_date")) if d.get("status") in ("Ended", "Canceled") else "",
                        "country": (d.get("origin_country") or [""])[0],
                        "label": nets[0].get("name", "") if nets else "",
                        "runtime": (d.get("episode_run_time") or [None])[0],
                    }
                )
                if key.season is not None and key.episode is not None:
                    ep = await self._cache.cached(
                        f"tmdb:tv:{d['id']}:{key.season}:{key.episode}",
                        lambda: self._tmdb(f"tv/{d['id']}/season/{key.season}/episode/{key.episode}"),
                    )
                    if ep:
                        r.update(
                            {
                                "track": ep.get("name") or r["track"],
                                "track_description": ep.get("overview") or "",
                                "air_date": ep.get("air_date") or "",
                                "runtime": ep.get("runtime") or r["runtime"],
                            }
                        )
                        if ep.get("still_path"):
                            r["artist_photos"] = _uniq([*r["artist_photos"], f"{TMDB_IMG}w1280{ep['still_path']}"])

        # TVmaze: free, no key. Fills in whatever TMDB didn't.
        show = await self._cache.cached(
            f"tvmaze:show:{norm(series)}",
            lambda: self._json(f"https://api.tvmaze.com/singlesearch/shows?q={quote(series)}&embed=cast"),
        )
        same = lambda a, b: bool(a and b) and (a == b or a in b or b in a)  # noqa: E731
        if show and (found or same(norm(show.get("name")), norm(series)) or not key.series):
            found = True
            sid = show.get("id")
            imgs = await self._cache.cached(
                f"tvmaze:images:{sid}", lambda: self._json(f"https://api.tvmaze.com/shows/{sid}/images")
            ) or []

            def img_of(kind: str) -> list[str]:
                return [
                    safe_url(((i.get("resolutions") or {}).get("original") or {}).get("url"))
                    for i in imgs
                    if i.get("type") == kind
                ]

            poster = safe_url((show.get("image") or {}).get("original"))
            backgrounds = img_of("background")
            net = show.get("network") or show.get("webChannel") or {}
            fill = {
                "artist": show.get("name") or series,
                "artist_photo": poster,
                "artist_background": (backgrounds or [poster])[0],
                "artist_banner": (img_of("banner") or [""])[0],
                "genres": show.get("genres") or [],
                "formed": _year(show.get("premiered")),
                "ended": _year(show.get("ended")) if show.get("status") == "Ended" else "",
                "country": ((net.get("country") or {}).get("name")) or "",
                "label": net.get("name") or "",
                "website": safe_url(show.get("officialSite")),
                "bio": strip_html(show.get("summary")),
                "bio_source": "TVmaze" if show.get("summary") else "",
                "bio_url": safe_url(show.get("url")),
                "runtime": show.get("averageRuntime") or show.get("runtime"),
                "rating": (show.get("rating") or {}).get("average"),
                "cast": [
                    ((c.get("person") or {}).get("name"))
                    for c in ((show.get("_embedded") or {}).get("cast") or [])[:8]
                    if (c.get("person") or {}).get("name")
                ],
            }
            for k, v in fill.items():
                if v and not r.get(k):
                    r[k] = v
            r["tvmaze_url"] = safe_url(show.get("url"))
            imdb = (show.get("externals") or {}).get("imdb")
            if imdb and not r["imdb_url"]:
                r["imdb_url"] = f"https://www.imdb.com/title/{imdb}/"
            r["artist_photos"] = _uniq([*r["artist_photos"], poster, *backgrounds[:4]])

            if not r["track_description"]:
                ep = None
                if key.season is not None and key.episode is not None:
                    ep = await self._cache.cached(
                        f"tvmaze:ep:{sid}:{key.season}:{key.episode}",
                        lambda: self._json(
                            f"https://api.tvmaze.com/shows/{sid}/episodebynumber?season={key.season}&number={key.episode}"
                        ),
                    )
                elif key.series and key.title:
                    eps = await self._cache.cached(
                        f"tvmaze:eps:{sid}", lambda: self._json(f"https://api.tvmaze.com/shows/{sid}/episodes")
                    ) or []
                    ep = next((e for e in eps if norm(e.get("name")) == norm(key.title)), None)
                if ep:
                    r.update(
                        {
                            "track": ep.get("name") or r["track"],
                            "track_description": strip_html(ep.get("summary")),
                            "air_date": r["air_date"] or ep.get("airdate") or "",
                            "season": r["season"] if r["season"] is not None else ep.get("season"),
                            "episode": r["episode"] if r["episode"] is not None else ep.get("number"),
                        }
                    )
                    if r["season"] is not None and not r["album"]:
                        r["album"] = f"Season {r['season']}"
                    still = safe_url((ep.get("image") or {}).get("original"))
                    if still:
                        r["artist_photos"] = _uniq([*r["artist_photos"], still])

        if not found:
            return None
        if not r["music_video_id"]:
            _search_link(r, f"{r['artist']} trailer")
        return r

    async def video(self, key: MediaKey) -> dict[str, Any] | None:
        """Something video-ish with only a title: try it as a show, then as a movie."""
        if self._tmdb_key:
            d = await self._cache.cached(
                f"tmdb:multi:{norm(key.title)}",
                lambda: self._tmdb("search/multi", query=key.title, include_adult="false"),
            )
            hit = next(
                (x for x in (d or {}).get("results") or [] if x.get("media_type") in ("movie", "tv")), None
            )
            if hit and hit["media_type"] == "movie":
                return await self.movie(MediaKey("movie", key.title, key.artist))
            if hit:
                return await self.tv(MediaKey("tv", "", key.artist, key.title))
        tv = await self.tv(MediaKey("tv", "", key.artist, key.title))
        if tv and norm(tv["artist"]) == norm(key.title):
            return tv
        return await self.movie(MediaKey("movie", key.title, key.artist))

    # ---------------- YouTube ----------------

    async def youtube(self, key: MediaKey) -> dict[str, Any]:
        r = self._minimal(key)
        vid = key.content_id
        if not vid and key.title:
            found = await self._yt_search_any(f"{key.title} {key.artist}".strip())
            vid = (found or {}).get("video_id", "")
        if not vid:
            return r

        data = await self._cache.cached(f"yt:video:{vid}", lambda: self._yt_details(vid)) or {}
        thumb = f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"
        r.update(
            {
                "artist": data.get("channel") or key.artist or r["artist"],
                "artist_photo": data.get("channel_image") or thumb,
                "artist_background": thumb,
                "artist_banner": data.get("banner", ""),
                "artist_photos": _uniq([data.get("channel_image", ""), thumb, data.get("banner", "")]),
                "genres": (data.get("tags") or [])[:6],
                "website": data.get("channel_url", ""),
                "bio": data.get("channel_description", ""),
                "bio_source": "YouTube" if data.get("channel_description") else "",
                "bio_url": data.get("channel_url", ""),
                "listeners": data.get("subscribers") or 0,
                "track": data.get("title") or key.title,
                "track_description": data.get("description", ""),
                "air_date": (data.get("published") or "")[:10],
                "formed": _year(data.get("published")),
                "views": data.get("views"),
            }
        )
        _video(r, vid, data.get("title") or key.title, data.get("channel") or key.artist, "Player")
        return r

    async def _yt_search_any(self, title: str) -> dict | None:
        key = self.music._yt_key  # noqa: SLF001
        if not key:
            return None

        async def fetch() -> dict | None:
            d = await self._json(
                "https://www.googleapis.com/youtube/v3/search?part=snippet&type=video&maxResults=1"
                f"&q={quote(title)}&key={quote(key)}"
            )
            item = ((d or {}).get("items") or [None])[0]
            return {"video_id": ((item or {}).get("id") or {}).get("videoId", "")} if item else None

        return await self._cache.cached(f"yt:any:{norm(title)}", fetch)

    async def _yt_details(self, vid: str) -> dict[str, Any] | None:
        key = self.music._yt_key  # noqa: SLF001
        if key:
            d = await self._json(
                "https://www.googleapis.com/youtube/v3/videos?part=snippet,statistics"
                f"&id={quote(vid)}&key={quote(key)}"
            )
            item = ((d or {}).get("items") or [None])[0]
            if item:
                sn, st = item.get("snippet") or {}, item.get("statistics") or {}
                out = {
                    "title": sn.get("title", ""),
                    "description": sn.get("description", ""),
                    "channel": sn.get("channelTitle", ""),
                    "channel_url": f"https://www.youtube.com/channel/{sn.get('channelId')}" if sn.get("channelId") else "",
                    "published": sn.get("publishedAt", ""),
                    "tags": sn.get("tags") or [],
                    "views": int(st["viewCount"]) if st.get("viewCount") else None,
                }
                if sn.get("channelId"):
                    c = await self._json(
                        "https://www.googleapis.com/youtube/v3/channels?part=snippet,brandingSettings,statistics"
                        f"&id={quote(sn['channelId'])}&key={quote(key)}"
                    )
                    ch = ((c or {}).get("items") or [None])[0] or {}
                    csn = ch.get("snippet") or {}
                    thumbs = csn.get("thumbnails") or {}
                    out.update(
                        {
                            "channel_image": safe_url((thumbs.get("high") or thumbs.get("medium") or {}).get("url")),
                            "channel_description": csn.get("description", ""),
                            "banner": safe_url(
                                ((ch.get("brandingSettings") or {}).get("image") or {}).get("bannerExternalUrl")
                            ),
                            "subscribers": int((ch.get("statistics") or {}).get("subscriberCount") or 0),
                        }
                    )
                return out
        # No key: YouTube's oEmbed gives the title and channel for free.
        o = await self._json(
            f"https://www.youtube.com/oembed?format=json&url={quote(f'https://www.youtube.com/watch?v={vid}', safe='')}"
        )
        if not o:
            return None
        return {"title": o.get("title", ""), "channel": o.get("author_name", ""), "channel_url": safe_url(o.get("author_url"))}
