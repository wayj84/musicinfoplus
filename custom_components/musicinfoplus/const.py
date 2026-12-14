"""Constants for MusicInfoPlus."""

from __future__ import annotations

DOMAIN = "musicinfoplus"
VERSION = "1.1.1"

CONF_MEDIA_PLAYER = "media_player"
CONF_LASTFM_KEY = "lastfm_api_key"
CONF_AUDIODB_KEY = "audiodb_api_key"
CONF_CLEAR_WHEN_IDLE = "clear_when_idle"
CONF_SLIDESHOW_INTERVAL = "slideshow_interval"

DEFAULT_AUDIODB_KEY = "123"
DEFAULT_SLIDESHOW_INTERVAL = 15

FRONTEND_URL = "/musicinfoplus/musicinfoplus.js"

IDLE_STATES = {"off", "idle", "standby", "unavailable", "unknown"}

# Wait this long after a track change before looking it up, so skipping
# through a playlist doesn't fire a lookup for every track.
DEBOUNCE_SECONDS = 1.0
