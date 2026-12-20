"""Podcasts, TV, movies and YouTube. All shows, podcasts and people here are made up."""

import re

from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.musicinfoplus.media import clean_podcast_name, detect

from .test_integration import PLAYER, _play, _setup

FEED = """<?xml version="1.0"?><rss><channel>
<title>Garden Talk</title><link>https://gardentalk.example.com</link>
<description><![CDATA[<p>A weekly show about <b>gardens</b>.</p>]]></description>
<itunes:image href="https://feeds.example.com/garden-art.jpg"/>
<item><title>Episode 12: Tomatoes</title><description>Feed text about tomatoes.</description></item>
</channel></rss>"""


def mock_media_apis(aioclient_mock: AiohttpClientMocker) -> None:
    # Podcasts
    aioclient_mock.get(
        re.compile(r"itunes\.apple\.com/search\?media=podcast&entity=podcast&.*term=Garden%20Talk$"),
        json={"results": [{
            "collectionId": 111, "collectionName": "Garden Talk", "artistName": "Garden Media",
            "artworkUrl600": "https://is1.mzstatic.com/cover.jpg", "feedUrl": "https://feeds.example.com/garden.xml",
            "genres": ["Home & Garden", "Podcasts"], "country": "AUS",
            "collectionViewUrl": "https://podcasts.apple.com/au/podcast/garden-talk/id111",
        }]},
    )
    aioclient_mock.get(re.compile(r"itunes\.apple\.com/search\?media=podcast&entity=podcast&"), json={"results": []})
    aioclient_mock.get(
        re.compile(r"itunes\.apple\.com/search\?media=podcast&entity=podcastEpisode&"),
        json={"results": [{
            "collectionId": 111, "collectionName": "Garden Talk", "trackName": "Episode 12: Tomatoes",
            "description": "All about tomatoes.", "releaseDate": "2026-12-15T00:00:00Z", "trackTimeMillis": 2880000,
            "artworkUrl600": "https://is1.mzstatic.com/ep12.jpg", "trackViewUrl": "https://podcasts.apple.com/ep12",
        }]},
    )
    aioclient_mock.get("https://feeds.example.com/garden.xml", text=FEED)
    # TV (TVmaze, no key)
    aioclient_mock.get(
        re.compile(r"api\.tvmaze\.com/singlesearch/shows\?q=The%20Garden%20Show"),
        json={
            "id": 42, "name": "The Garden Show", "genres": ["Documentary"], "premiered": "2019-03-01",
            "status": "Running", "network": {"name": "Channel 9 Gardens", "country": {"name": "Australia"}},
            "summary": "<p>A show about gardens.</p>", "image": {"original": "https://static.tvmaze.com/poster.jpg"},
            "rating": {"average": 7.9}, "averageRuntime": 30, "url": "https://www.tvmaze.com/shows/42",
            "externals": {"imdb": "tt0000042"}, "_embedded": {"cast": [{"person": {"name": "Jo Planter"}}]},
        },
    )
    aioclient_mock.get(re.compile(r"api\.tvmaze\.com/singlesearch"), status=404, json={})
    aioclient_mock.get(
        "https://api.tvmaze.com/shows/42/episodes",
        json=[{"name": "Seeds", "season": 2, "number": 4},
              {"name": "Pruning", "summary": "<p>How to prune.</p>", "airdate": "2026-11-01", "season": 2, "number": 5}],
    )
    aioclient_mock.get(re.compile(r"wikipedia\.org/w/api\.php"), json={"query": {"search": []}})
    aioclient_mock.get(
        "https://api.tvmaze.com/shows/42/images",
        json=[{"type": "background", "resolutions": {"original": {"url": "https://static.tvmaze.com/bg.jpg"}}}],
    )
    aioclient_mock.get(
        re.compile(r"api\.tvmaze\.com/shows/42/episodebynumber\?season=2&number=5"),
        json={"name": "Pruning", "summary": "<p>How to prune.</p>", "airdate": "2026-11-01", "season": 2, "number": 5,
              "image": {"original": "https://static.tvmaze.com/still.jpg"}},
    )
    # Movies (TMDB)
    aioclient_mock.get(re.compile(r"themoviedb\.org/3/configuration\?api_key=BADTMDB"), status=401, json={})
    aioclient_mock.get(re.compile(r"themoviedb\.org/3/configuration"), json={"images": {}})
    aioclient_mock.get(
        re.compile(r"themoviedb\.org/3/search/movie\?.*query=Seed%20Story.*year=2024"),
        json={"results": [{"id": 7, "title": "Seed Story"}]},
    )
    aioclient_mock.get(
        re.compile(r"themoviedb\.org/3/movie/7\?"),
        json={
            "id": 7, "title": "Seed Story", "poster_path": "/p.jpg", "backdrop_path": "/b.jpg",
            "genres": [{"name": "Documentary"}], "overview": "A seed grows.", "tagline": "Size isn't everything.",
            "release_date": "2024-05-01", "runtime": 95, "vote_average": 7.25,
            "production_countries": [{"name": "New Zealand"}], "production_companies": [{"name": "Leaf Films"}],
            "images": {"backdrops": [{"file_path": "/b2.jpg"}], "logos": [{"file_path": "/logo.png", "iso_639_1": "en"}]},
            "videos": {"results": [{"site": "YouTube", "type": "Trailer", "official": True, "key": "TRAILER0001", "name": "Official Trailer"}]},
            "credits": {"cast": [{"name": "Ann Sprout"}], "crew": [{"job": "Director", "name": "Dee Rector"}]},
            "external_ids": {"imdb_id": "tt7"}, "recommendations": {"results": [{"id": 8, "title": "Root Cause"}]},
        },
    )
    # YouTube without a key: oEmbed
    aioclient_mock.get(
        re.compile(r"youtube\.com/oembed\?.*VIDEO000001"),
        json={"title": "How to grow carrots", "author_name": "Garden Channel", "author_url": "https://www.youtube.com/@garden"},
    )


def test_detect():
    def st(state="playing", **attrs):
        return State(PLAYER, state, attrs)

    assert detect(st(media_content_type="music", media_artist="A", media_title="B")).kind == "music"
    pod = detect(st(media_content_type="podcast", media_artist="Show", media_title="Ep 1", app_name="Podcasts"))
    assert (pod.kind, pod.title, pod.artist) == ("podcast", "Ep 1", "Show")
    tv = detect(st(media_content_type="tvshow", media_series_title="Show", media_season=2, media_episode="5", media_title="Ep"))
    assert (tv.kind, tv.series, tv.season, tv.episode) == ("tv", "Show", 2, 5)
    assert detect(st(media_content_type="movie", media_title="Film")).kind == "movie"
    yt = detect(st(media_content_type="video", app_name="YouTube", media_content_id="VIDEO000001", media_title="T"))
    assert (yt.kind, yt.content_id) == ("youtube", "VIDEO000001")
    # Netflix-style title with the episode in it
    parsed = detect(st(media_content_type="video", media_title="Some Show - S03E07 - The Name"))
    assert (parsed.kind, parsed.series, parsed.season, parsed.episode, parsed.title) == ("tv", "Some Show", 3, 7, "The Name")
    # Nothing to look up: YouTube with no title or id, live TV, paused-off players
    assert detect(st(media_content_type="video", app_name="YouTube")) is None
    assert detect(st(media_content_type="channel", media_title="News")) is None
    assert detect(st("off", media_content_type="movie", media_title="Film")) is None
    # Album/duration don't make a new key, so they don't cause a second lookup
    assert detect(st(media_content_type="podcast", media_title="E", media_artist="S", media_album_name="1 Jan")) == detect(
        st(media_content_type="podcast", media_title="E", media_artist="S", media_album_name="2 Jan")
    )


def test_detect_streaming_apps():
    def st(**attrs):
        return State(PLAYER, "playing", attrs)

    # Netflix on an iPad, as reported over Bluetooth: wrong content type, details in title and album
    k = detect(st(
        media_content_type="music", app_name="Netflix", media_artist="",
        media_title="Netflix - Garden Wars with Jo Planter",
        media_album_name="Netflix - S1:E1 “Has This Ever Happened To You?”",
    ))
    assert (k.kind, k.series, k.season, k.episode, k.title) == ("tv", "Garden Wars with Jo Planter", 1, 1, "Has This Ever Happened To You?")
    assert k.raw_title == "Netflix - Garden Wars with Jo Planter"
    # Other ways apps write the episode
    k = detect(st(app_name="Stan", media_title="Garden Wars", media_album_name="S02E05 - Pruning"))
    assert (k.kind, k.season, k.episode, k.title) == ("tv", 2, 5, "Pruning")
    k = detect(st(app_name="Disney+", media_title="Garden Wars", media_artist="Season 3, Episode 7: Roots"))
    assert (k.kind, k.season, k.episode, k.title) == ("tv", 3, 7, "Roots")
    # No episode info: probably a movie, so try both
    k = detect(st(media_content_type="music", app_name="Netflix", media_title="Netflix - Seed Story"))
    assert (k.kind, k.title) == ("video", "Seed Story")
    # Just the app name: nothing to look up
    assert detect(st(app_name="Netflix", media_title="Netflix")) is None
    # Android TV reports package names, usually with no title at all
    assert detect(st(app_name="com.netflix.ninja")) is None
    k = detect(st(app_name="com.disney.disneyplus", media_title="Garden Wars", media_album_name="S1:E2 Seeds"))
    assert (k.kind, k.app, k.series, k.season, k.episode, k.title) == ("tv", "Disney+", "Garden Wars", 1, 2, "Seeds")
    assert detect(st(app_name="au.com.stan.and", media_title="Garden Wars")).app == "Stan"
    assert detect(st(app_name="au.com.streamotion.ares.tv", media_title="Garden Wars")).app == "Binge"
    # App name stuck on the end of the title; "1x05" numbering
    k = detect(st(app_name="Prime Video", media_title="Seed Story | Prime Video"))
    assert (k.kind, k.title) == ("video", "Seed Story")
    k = detect(st(app_name="SBS On Demand", media_title="Garden Wars 2x05 Pruning"))
    assert (k.kind, k.series, k.season, k.episode, k.title) == ("tv", "Garden Wars", 2, 5, "Pruning")
    # Episode name as the title, show as the artist, numbers in the album
    k = detect(st(app_name="Apple TV", media_title="Pruning", media_artist="The Garden Show", media_album_name="S2 E5"))
    assert (k.kind, k.series, k.alt_series, k.season, k.episode) == ("tv", "Pruning", "The Garden Show", 2, 5)
    # Episode name as the title, show as the artist, no numbers: a guess, checked by the lookup
    k = detect(st(app_name="ABC iview", media_title="Pruning", media_artist="The Garden Show"))
    assert (k.kind, k.series, k.title, k.guessed) == ("tv", "The Garden Show", "Pruning", True)
    # Music apps are untouched, including ones whose names look like video apps
    assert detect(st(media_content_type="music", app_name="Spotify", media_artist="A", media_title="B")).kind == "music"
    assert detect(st(media_content_type="music", app_name="YouTube Music", media_artist="A", media_title="B")).kind == "music"
    assert detect(st(media_content_type="music", app_name="Plexamp", media_artist="A", media_title="B")).kind == "music"
    # Podcast apps that say "music"
    k = detect(st(media_content_type="music", app_name="Pocket Casts", media_artist="Garden Talk", media_title="Ep 1"))
    assert (k.kind, k.app) == ("podcast", "Pocket Casts")
    # YouTube on an iPad, which says "music": title and channel
    k = detect(st(media_content_type="music", app_name="YouTube", media_artist="Garden Channel", media_title="How to grow carrots"))
    assert (k.kind, k.title, k.artist) == ("youtube", "How to grow carrots", "Garden Channel")
    assert detect(st(media_content_type="music", app_name="YouTube", media_title="YouTube")) is None


def test_clean_podcast_name():
    assert clean_podcast_name("Garden Talk (AD-FREE+BONUS EPS) — Private to Some Person") == "Garden Talk"
    assert clean_podcast_name("Garden Talk (Ad-Free) - Private to Some Person") == "Garden Talk"
    assert clean_podcast_name("Garden Talk [Patreon]") == "Garden Talk"
    assert clean_podcast_name("Garden Talk Presents — Private Feed for Some Person") == "Garden Talk Presents"
    assert clean_podcast_name("Ask Me Another") == "Ask Me Another"  # nothing to strip


def _ids(hass, entry):
    return {e.translation_key: e.entity_id for e in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)}


async def test_podcast(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker):
    mock_media_apis(aioclient_mock)
    entry = await _setup(hass, aioclient_mock)
    ids = _ids(hass, entry)
    await _play(
        hass, "Garden Talk (AD-FREE+BONUS EPS) — Private to Some Person", "Episode 12: Tomatoes",
        media_content_type="podcast", app_name="Podcasts", media_album_name="15 December 2026", media_duration=2880,
    )
    assert hass.states.get(ids["media_type"]).state == "podcast"
    a = hass.states.get(ids["artist"])
    assert a.state == "Garden Talk"
    assert a.attributes["label"] == "Garden Media"
    assert a.attributes["genres"] == ["Home & Garden"]
    assert hass.states.get(ids["bio"]).attributes["text"] == "A weekly show about gardens."
    t = hass.states.get(ids["track_info"])
    assert t.state == "Episode 12: Tomatoes"
    assert t.attributes["description"] == "All about tomatoes."
    assert t.attributes["air_date"] == "2026-12-15" and t.attributes["runtime"] == 48
    assert hass.states.get(ids["artist_photo"]).attributes["url"] == "https://is1.mzstatic.com/cover.jpg"
    assert hass.states.get(ids["artist_fanart"]).attributes["url"] == "https://is1.mzstatic.com/ep12.jpg"
    assert hass.states.get(ids["lyrics"]).state == "unknown"  # lyrics are music-only
    # Episode search must not send the private feed's name anywhere
    assert not any("Private" in str(call[1]) for call in aioclient_mock.mock_calls)


async def test_podcast_label_on_music_falls_back(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker):
    """Some players keep saying 'podcast' after switching to music."""
    mock_media_apis(aioclient_mock)
    entry = await _setup(hass, aioclient_mock)
    ids = _ids(hass, entry)
    await _play(hass, "Coldplay", "Yellow", media_content_type="podcast", app_name="Podcasts")
    assert hass.states.get(ids["media_type"]).state == "music"
    assert hass.states.get(ids["artist"]).state == "Coldplay"
    assert hass.states.get(ids["genre"]).state == "Pop Rock"


async def test_tv_without_keys(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker):
    mock_media_apis(aioclient_mock)
    entry = await _setup(hass, aioclient_mock)
    ids = _ids(hass, entry)
    await _play(
        hass, "", "Pruning", media_content_type="tvshow", media_series_title="The Garden Show",
        media_season=2, media_episode=5,
    )
    assert hass.states.get(ids["media_type"]).state == "tv"
    a = hass.states.get(ids["artist"])
    assert a.state == "The Garden Show"
    assert a.attributes["label"] == "Channel 9 Gardens" and a.attributes["country"] == "Australia"
    assert a.attributes["cast"] == ["Jo Planter"]
    t = hass.states.get(ids["track_info"])
    assert (t.state, t.attributes["season"], t.attributes["episode"]) == ("Pruning", 2, 5)
    assert t.attributes["description"] == "How to prune."
    assert hass.states.get(ids["bio"]).attributes["text"] == "A show about gardens."
    assert hass.states.get(ids["artist_photo"]).attributes["url"] == "https://static.tvmaze.com/poster.jpg"
    assert hass.states.get(ids["artist_fanart"]).attributes["url"] == "https://static.tvmaze.com/bg.jpg"
    assert hass.states.get(ids["origin"]).attributes["imdb_url"] == "https://www.imdb.com/title/tt0000042/"
    # no trailer without TMDB, so the video entity offers a search
    assert hass.states.get(ids["music_video"]).state.startswith("https://www.youtube.com/results?search_query=The%20Garden%20Show")


async def test_movie_with_tmdb(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker):
    mock_media_apis(aioclient_mock)
    entry = await _setup(hass, aioclient_mock, tmdb_api_key="TMDBKEY")
    ids = _ids(hass, entry)
    await _play(hass, "", "Seed Story (2024)", media_content_type="movie")
    assert hass.states.get(ids["media_type"]).state == "movie"
    a = hass.states.get(ids["artist"])
    assert a.state == "Seed Story"
    assert a.attributes["director"] == "Dee Rector" and a.attributes["runtime"] == 95
    assert hass.states.get(ids["genre"]).state == "Documentary"
    assert hass.states.get(ids["artist_photo"]).attributes["url"] == "https://image.tmdb.org/t/p/w780/p.jpg"
    assert hass.states.get(ids["artist_logo"]).attributes["url"] == "https://image.tmdb.org/t/p/w500/logo.png"
    assert hass.states.get(ids["music_video"]).state == "https://www.youtube.com/watch?v=TRAILER0001"
    assert hass.states.get(ids["similar_artists"]).state == "Root Cause"
    assert hass.states.get(ids["track_info"]).attributes["rating"] == 7.2
    # a bad TMDB key is refused in the options
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"tmdb_api_key": "BADTMDB"})
    assert result["errors"] == {"tmdb_api_key": "invalid_tmdb_key"}


async def test_netflix_episode(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker):
    mock_media_apis(aioclient_mock)
    entry = await _setup(hass, aioclient_mock)
    ids = _ids(hass, entry)
    await _play(
        hass, "", "Netflix - The Garden Show",
        media_content_type="music", app_name="Netflix", media_album_name="Netflix - S2:E5 “Pruning”",
    )
    assert hass.states.get(ids["media_type"]).state == "tv"
    assert hass.states.get(ids["artist"]).state == "The Garden Show"
    t = hass.states.get(ids["track_info"])
    assert (t.state, t.attributes["season"], t.attributes["episode"]) == ("Pruning", 2, 5)
    assert t.attributes["description"] == "How to prune."
    # the card matches the sensor to the player by the player's own title
    assert hass.states.get(ids["artist"]).attributes["media_title"] == "Netflix - The Garden Show"


async def test_show_in_artist_field(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker):
    """Episode as the title, show as the artist: the lookup works out which is the show."""
    mock_media_apis(aioclient_mock)
    entry = await _setup(hass, aioclient_mock)
    ids = _ids(hass, entry)
    await _play(hass, "The Garden Show", "Pruning", app_name="Apple TV", media_album_name="S2 E5")
    assert hass.states.get(ids["artist"]).state == "The Garden Show"
    assert hass.states.get(ids["track_info"]).attributes["description"] == "How to prune."
    assert hass.states.get(ids["media_type"]).attributes["app"] == "Apple TV"

    # No numbers at all: found by matching the episode name
    await _play(hass, "The Garden Show", "Pruning", app_name="ABC iview")
    t = hass.states.get(ids["track_info"])
    assert (t.state, t.attributes["season"], t.attributes["episode"]) == ("Pruning", 2, 5)

    # Guessed wrong (the artist isn't a show): falls back to treating it as a video
    await _play(hass, "Nobody In Particular", "Seed Story", app_name="ABC iview")
    assert hass.states.get(ids["media_type"]).state in ("video", "movie")
    assert hass.states.get(ids["artist"]).state == "Seed Story"


async def test_youtube_without_key(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker):
    mock_media_apis(aioclient_mock)
    entry = await _setup(hass, aioclient_mock)
    ids = _ids(hass, entry)
    await _play(
        hass, "", "How to grow carrots", media_content_type="video", app_name="YouTube", media_content_id="VIDEO000001",
    )
    assert hass.states.get(ids["media_type"]).state == "youtube"
    assert hass.states.get(ids["artist"]).state == "Garden Channel"
    assert hass.states.get(ids["music_video"]).state == "https://www.youtube.com/watch?v=VIDEO000001"
    assert hass.states.get(ids["artist_fanart"]).attributes["url"] == "https://i.ytimg.com/vi/VIDEO000001/hqdefault.jpg"
