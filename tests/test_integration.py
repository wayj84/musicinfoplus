"""End-to-end tests with the real Home Assistant test harness and mocked music APIs."""

from datetime import timedelta
import re
from unittest.mock import patch

import httpx
import pytest

from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.musicinfoplus.const import DOMAIN
from custom_components.musicinfoplus.lookup import artist_candidates, clean_title

PLAYER = "media_player.spotify"

COLDPLAY = {
    "artists": [
        {
            "strArtist": "Coldplay",
            "strGenre": "Alternative Rock",
            "strStyle": "Rock/Pop",
            "strMood": "Happy",
            "strBiographyEN": "Coldplay are a British rock band formed in London in 1997. " * 10,
            "intFormedYear": "1996",
            "strCountry": "London, England",
            "strLabel": "Parlophone",
            "strWebsite": "www.coldplay.com",
            "strArtistThumb": "https://r2.theaudiodb.com/thumb.jpg",
            "strArtistFanart": "https://r2.theaudiodb.com/f1.jpg",
            "strArtistFanart2": "https://r2.theaudiodb.com/f2.jpg",
            "strArtistLogo": "https://r2.theaudiodb.com/logo.png",
            "strArtistCutout": "javascript:alert(1)",
            "strMusicBrainzID": "cc197bad",
        }
    ]
}


def mock_apis(aioclient_mock: AiohttpClientMocker) -> None:
    aioclient_mock.get(re.compile(r"theaudiodb\.com/.*/search\.php\?s=Coldplay$"), json=COLDPLAY)
    aioclient_mock.get(
        re.compile(r"theaudiodb\.com/.*/searchtrack\.php\?s=Coldplay&t=Yellow$"),
        json={"track": [{"strGenre": "Pop Rock", "strMood": "Uplifting", "strDescriptionEN": "A song.", "strAlbum": "Parachutes",
                         "strMusicVid": "http://www.youtube.com/watch?v=AAAAAAAAAAA"}]},
    )
    aioclient_mock.get(re.compile(r"theaudiodb\.com"), json={"artists": None, "track": None})
    aioclient_mock.get(
        re.compile(r"musicbrainz\.org/ws/2/artist\?"),
        json={"artists": [{"id": "mb-obscure", "name": "Obscure Band", "score": 100}]},
    )
    aioclient_mock.get(
        re.compile(r"musicbrainz\.org/ws/2/artist/mb-obscure"),
        json={
            "genres": [{"name": "shoegaze", "count": 3}],
            "area": {"name": "Adelaide"},
            "life-span": {"begin": "2015-02"},
            "relations": [{"type": "wikidata", "url": {"resource": "https://www.wikidata.org/wiki/Q123"}}],
        },
    )
    aioclient_mock.get(
        re.compile(r"wikidata\.org"), json={"entities": {"Q123": {"sitelinks": {"enwiki": {"title": "Obscure Band"}}}}}
    )
    aioclient_mock.get(
        re.compile(r"wikipedia\.org/api/rest_v1/page/summary/Obscure_Band"),
        json={
            "type": "standard",
            "extract": "Obscure Band is an Australian shoegaze band.",
            "originalimage": {"source": "https://upload.wikimedia.org/x.jpg"},
            "content_urls": {"desktop": {"page": "https://en.wikipedia.org/wiki/Obscure_Band"}},
        },
    )
    aioclient_mock.get(
        re.compile(r"audioscrobbler\.com.*api_key=BAD"), json={"error": 10, "message": "Invalid API key"}
    )
    aioclient_mock.get(
        re.compile(r"lrclib\.net/api/get\?artist_name=Coldplay&track_name=Yellow&duration=269"),
        json={
            "id": 1,
            "trackName": "Yellow",
            "artistName": "Coldplay",
            "duration": 269,
            "instrumental": False,
            "plainLyrics": "line one\nline two\nline three",
            "syncedLyrics": "[00:00.00] line one\n[00:05.00] line two\n[00:10.50] line three",
        },
    )
    aioclient_mock.get(re.compile(r"lrclib\.net/api/search"), json=[])
    aioclient_mock.get(re.compile(r"googleapis\.com/youtube/v3/videoCategories.*key=BADYT"), status=400, json={})
    aioclient_mock.get(re.compile(r"googleapis\.com/youtube/v3/videoCategories"), json={"items": []})
    aioclient_mock.get(
        re.compile(r"googleapis\.com/youtube/v3/search.*Obscure"),
        json={"items": [
            {"id": {"videoId": "ZZZZZZZZZZZ"}, "snippet": {"title": "Something (fan cover)", "channelTitle": "Random"}},
            {"id": {"videoId": "BBBBBBBBBBB"}, "snippet": {"title": "Obscure Band - Something (Official Music Video)",
                                                       "channelTitle": "Obscure Band"}},
        ]},
    )
    aioclient_mock.get(re.compile(r"lrclib\.net/api/get"), status=404, json={"statusCode": 404})


from .conftest import FETCHED


def test_name_cleanup():
    assert clean_title("Yellow - 2011 Remaster") == "Yellow"
    assert clean_title("Song (feat. Someone)") == "Song"
    assert clean_title("Song (Live at Wembley)") == "Song"
    assert artist_candidates("Coldplay feat. Rihanna") == ["Coldplay feat. Rihanna", "Coldplay"]
    assert artist_candidates("Simon & Garfunkel") == ["Simon & Garfunkel", "Simon"]


async def _setup(hass: HomeAssistant, aioclient_mock, **options):
    mock_apis(aioclient_mock)
    assert await async_setup_component(hass, "http", {})
    hass.states.async_set(PLAYER, "idle", {"friendly_name": "Spotify"})
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"media_player": PLAYER, "lastfm_api_key": "", **options}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY, result
    await hass.async_block_till_done()
    return result["result"]


async def _play(hass, artist, title, **extra):
    hass.states.async_set(
        PLAYER, "playing", {"friendly_name": "Spotify", "media_artist": artist, "media_title": title, **extra}
    )
    await hass.async_block_till_done()
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=2))
    await hass.async_block_till_done(wait_background_tasks=True)


async def test_full_flow(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, hass_client):
    entry = await _setup(hass, aioclient_mock)
    assert entry.title == "MusicInfoPlus Spotify"

    ent_reg = er.async_get(hass)
    ids = {e.translation_key: e.entity_id for e in er.async_entries_for_config_entry(ent_reg, entry.entry_id)}
    print(ids)
    assert len(ids) == 18

    # Nothing playing yet
    assert hass.states.get(ids["artist"]).state == "unknown"

    await _play(hass, "Coldplay feat. Someone", "Yellow - 2011 Remaster")

    artist = hass.states.get(ids["artist"])
    assert artist.state == "Coldplay"
    assert artist.attributes["track_genres"] == ["Pop Rock"]
    assert "Alternative Rock" in artist.attributes["genres"]
    assert artist.attributes["website"] == "https://www.coldplay.com"
    assert all(p.startswith("https://") for p in artist.attributes["artist_photos"])
    assert artist.attributes["source_entity"] == PLAYER

    assert hass.states.get(ids["genre"]).state == "Pop Rock"
    bio = hass.states.get(ids["bio"])
    assert len(bio.state) <= 255 and bio.state.endswith(".")
    assert len(bio.attributes["text"]) > 255
    assert hass.states.get(ids["track_info"]).attributes["album"] == "Parachutes"
    assert hass.states.get(ids["origin"]).state == "London, England"
    assert hass.states.get(ids["origin"]).attributes["formed"] == "1996"

    photo = hass.states.get(ids["artist_photo"])
    assert photo.attributes["url"] == "https://r2.theaudiodb.com/thumb.jpg"
    assert photo.attributes["entity_picture"].startswith("/api/image_proxy/")
    assert hass.states.get(ids["artist_fanart"]).attributes["url"].endswith("f1.jpg")
    assert hass.states.get(ids["artist_logo"]).attributes["url"].endswith("logo.png")

    # The image proxy serves the remote picture
    client = await hass_client()
    # Downloaded in the background as soon as the track changed
    assert "https://r2.theaudiodb.com/thumb.jpg" in FETCHED
    n = len(FETCHED)
    assert "&v=" in photo.attributes["entity_picture"]
    resp = await client.get(photo.attributes["entity_picture"])
    assert resp.status == 200
    assert await resp.read() == b"\xff\xd8\xffJPEGDATA"
    assert len(FETCHED) == n  # served from the prefetch, no second download

    # Extra images: only one spare photo, so 2-4 are blank
    assert hass.states.get(ids["artist_image_1"]).attributes["url"].endswith("f2.jpg")
    for n in (2, 3, 4):
        assert hass.states.get(ids[f"artist_image_{n}"]).state == "unavailable"

    # Music video from TheAudioDB
    mv = hass.states.get(ids["music_video"])
    assert mv.state == "https://www.youtube.com/watch?v=AAAAAAAAAAA"
    assert mv.attributes["source"] == "TheAudioDB"
    assert mv.attributes["embed_url"] == "https://www.youtube.com/embed/AAAAAAAAAAA"
    assert hass.states.get(ids["music_video_thumbnail"]).attributes["url"] == "https://i.ytimg.com/vi/AAAAAAAAAAA/hqdefault.jpg"

    # Card JS is served
    resp = await client.get("/musicinfoplus/musicinfoplus.js")
    assert resp.status == 200
    assert "musicinfoplus-card" in await resp.text()

    # Same track again after pausing: cached, no new requests
    calls = aioclient_mock.call_count
    hass.states.async_set(PLAYER, "paused", {"media_artist": "Coldplay feat. Someone", "media_title": "Yellow - 2011 Remaster"})
    await hass.async_block_till_done()
    assert hass.states.get(ids["artist"]).state == "Coldplay"  # kept while paused
    await _play(hass, "Coldplay feat. Someone", "Yellow - 2011 Remaster")
    assert aioclient_mock.call_count == calls

    # Fallback path: MusicBrainz + Wikipedia
    await _play(hass, "Obscure Band", "Something")
    a = hass.states.get(ids["artist"])
    assert a.state == "Obscure Band"
    assert a.attributes["bio_source"] == "Wikipedia"
    assert a.attributes["artist_photo"] == "https://upload.wikimedia.org/x.jpg"
    assert hass.states.get(ids["genre"]).state == "Shoegaze"
    assert hass.states.get(ids["origin"]).state == "Adelaide"
    assert hass.states.get(ids["artist_logo"]).state == "unavailable"
    # No video and no YouTube key: falls back to a search link
    mv = hass.states.get(ids["music_video"])
    assert mv.state.startswith("https://www.youtube.com/results?search_query=Obscure%20Band%20Something")
    assert mv.attributes["found"] is False
    assert hass.states.get(ids["music_video_thumbnail"]).state == "unavailable"

    # Refresh action
    await hass.services.async_call(DOMAIN, "refresh", {"clear_cache": True}, blocking=True)

    # Unload cleanly
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_lyrics(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, freezer):
    entry = await _setup(hass, aioclient_mock)
    ids = {
        e.translation_key: e.entity_id
        for e in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
    }
    await _play(
        hass, "Coldplay", "Yellow - 2011 Remaster",
        media_duration=269, media_position=0, media_position_updated_at=dt_util.utcnow(),
    )
    lyr = hass.states.get(ids["lyrics"])
    assert lyr.state == "synced"
    assert lyr.attributes["text"].startswith("line one")
    assert len(lyr.attributes["lines"]) == 3
    assert "lyrics" not in hass.states.get(ids["artist"]).attributes

    line = hass.states.get(ids["lyrics_line"])
    assert line.state == "line one"
    assert line.attributes["next_line"] == "line two"

    freezer.tick(6)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    line = hass.states.get(ids["lyrics_line"])
    assert line.state == "line two"
    assert line.attributes["previous_line"] == "line one"

    # Seeking (the player reports a new position) jumps straight to the right line
    attrs = dict(hass.states.get(PLAYER).attributes)
    attrs.update(media_position=11, media_position_updated_at=dt_util.utcnow())
    hass.states.async_set(PLAYER, "playing", attrs)
    await hass.async_block_till_done()
    assert hass.states.get(ids["lyrics_line"]).state == "line three"

    # A track with no lyrics clears it
    await _play(hass, "Coldplay", "Clocks", media_duration=300, media_position=0,
                media_position_updated_at=dt_util.utcnow())
    assert hass.states.get(ids["lyrics"]).state == "not_found"
    assert hass.states.get(ids["lyrics_line"]).state == "unknown"


async def test_clear_when_idle(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker):
    entry = await _setup(hass, aioclient_mock, clear_when_idle=True)
    ent_reg = er.async_get(hass)
    artist_id = next(
        e.entity_id for e in er.async_entries_for_config_entry(ent_reg, entry.entry_id) if e.translation_key == "artist"
    )
    await _play(hass, "Coldplay", "Yellow")
    assert hass.states.get(artist_id).state == "Coldplay"
    hass.states.async_set(PLAYER, "idle", {})
    await hass.async_block_till_done()
    assert hass.states.get(artist_id).state == "unknown"


async def test_bad_lastfm_key_and_duplicate(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker):
    entry = await _setup(hass, aioclient_mock)
    # duplicate player is refused
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"media_player": PLAYER})
    assert result["type"] is FlowResultType.ABORT

    # options flow rejects a bad key
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"lastfm_api_key": "BAD"})
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"lastfm_api_key": "invalid_lastfm_key"}


async def test_track_change_with_brief_pause(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker):
    """Many players flick to paused/idle for a moment when the track changes."""
    entry = await _setup(hass, aioclient_mock)
    ent_reg = er.async_get(hass)
    artist_id = next(
        e.entity_id for e in er.async_entries_for_config_entry(ent_reg, entry.entry_id) if e.translation_key == "artist"
    )
    await _play(hass, "Coldplay", "Yellow")
    assert hass.states.get(artist_id).state == "Coldplay"

    attrs = {"media_artist": "Obscure Band", "media_title": "Something"}
    hass.states.async_set(PLAYER, "playing", attrs)
    await hass.async_block_till_done()
    hass.states.async_set(PLAYER, "idle", attrs)  # blip before the debounce fires
    await hass.async_block_till_done()
    hass.states.async_set(PLAYER, "playing", attrs)
    await hass.async_block_till_done()
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=5))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(artist_id).state == "Obscure Band"


async def test_youtube_search(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker):
    entry = await _setup(hass, aioclient_mock, youtube_api_key="GOODYT")
    mv_id = next(
        e.entity_id for e in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
        if e.translation_key == "music_video"
    )
    await _play(hass, "Obscure Band", "Something")
    mv = hass.states.get(mv_id)
    # picks the official video by the artist, not the first result
    assert mv.state == "https://www.youtube.com/watch?v=BBBBBBBBBBB"
    assert mv.attributes["source"] == "YouTube"
    assert mv.attributes["channel"] == "Obscure Band"

    # A bad key is rejected in the options
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"youtube_api_key": "BADYT"})
    assert result["errors"] == {"youtube_api_key": "invalid_youtube_key"}


async def test_fast_update_and_single_image_download(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, hass_client):
    import asyncio

    from .conftest import FETCHED

    entry = await _setup(hass, aioclient_mock)
    ids = {e.translation_key: e.entity_id for e in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)}
    hass.states.async_set(PLAYER, "playing", {"media_artist": "Coldplay", "media_title": "Yellow"})
    await hass.async_block_till_done()
    assert entry.runtime_data.wait == 0.5  # default wait after a track change

    # Make the image download slow, and ask for the picture while it's still downloading
    gate = asyncio.Event()

    async def slow_fetch(self, url):
        FETCHED.append(url)
        await gate.wait()
        return httpx.Response(200, content=b"\xff\xd8\xffSLOW", headers={"content-type": "image/jpeg"})

    with patch("custom_components.musicinfoplus.image.MusicInfoImage._fetch_url", slow_fetch):
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=0.6))
        await hass.async_block_till_done()
        assert hass.states.get(ids["artist"]).state == "Coldplay"
        photo = hass.states.get(ids["artist_photo"])
        client = await hass_client()
        req = asyncio.ensure_future(client.get(photo.attributes["entity_picture"]))
        await asyncio.sleep(0.05)
        gate.set()
        resp = await req
        assert resp.status == 200 and await resp.read() == b"\xff\xd8\xffSLOW"
    assert FETCHED.count("https://r2.theaudiodb.com/thumb.jpg") == 1  # downloaded once, not twice


async def test_wait_option(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker):
    entry = await _setup(hass, aioclient_mock)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"wait_seconds": 2})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.runtime_data.wait == 2.0
