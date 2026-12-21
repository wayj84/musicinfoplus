"""Constants for MusicInfoPlus."""

from __future__ import annotations

DOMAIN = "musicinfoplus"
VERSION = "1.4.3"

CONF_MEDIA_PLAYER = "media_player"
CONF_LASTFM_KEY = "lastfm_api_key"
CONF_AUDIODB_KEY = "audiodb_api_key"
CONF_CLEAR_WHEN_IDLE = "clear_when_idle"
CONF_LYRICS = "lyrics"
CONF_YOUTUBE_KEY = "youtube_api_key"
CONF_TMDB_KEY = "tmdb_api_key"

DEFAULT_AUDIODB_KEY = "123"

FRONTEND_URL = "/musicinfoplus/musicinfoplus.js"

IDLE_STATES = {"off", "idle", "standby", "unavailable", "unknown"}

# Wait this long after a track change before looking it up, so skipping through a
# playlist doesn't fire a lookup for every track, and players that send the artist and
# title separately have settled. Adjustable in the options.
CONF_WAIT = "wait_seconds"
DEFAULT_WAIT = 0.5
