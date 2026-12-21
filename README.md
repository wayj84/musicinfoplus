# MusicInfoPlus

A lightweight Home Assistant integration that watches a `media_player` and looks up more about whatever it's playing.

- **Music**: genres, mood, artist bio, photos, logo, where they're from, similar artists, lyrics and the music video
- **Podcasts**: the show's cover, description, publisher and genres, plus the episode's description, date and length
- **TV shows**: poster, backdrop, show and episode descriptions, network, cast, rating and trailer
- **Movies**: poster, backdrop, logo, overview, tagline, director, cast, runtime, rating and trailer
- **YouTube**: the video's title, channel, description and thumbnail

Everything it finds is available as **ordinary sensors and image entities**, so any card, template or automation can use it. It also includes its own dashboard card that shows it all together.

## What you get

For each media player you add, one device with these entities (names below assume a player called *Spotify*):

### Sensors (text)

| Entity | State | Useful attributes |
|---|---|---|
| `sensor.musicinfoplus_spotify_media_type` | `music`, `podcast`, `tv`, `movie`, `youtube` or `video` | Use it in conditional cards to show different things for each |
| `sensor.musicinfoplus_spotify_artist` | Artist name | **Everything** below in one place, so a single entity can drive a whole card |
| `sensor.musicinfoplus_spotify_genre` | Main genre, e.g. `Pop Rock` | `genres`, `track_genres`, `all_genres`, `mood` |
| `sensor.musicinfoplus_spotify_artist_bio` | First 255 characters of the bio | `text` (full bio), `summary` (about 600 characters), `source`, `url` |
| `sensor.musicinfoplus_spotify_track_info` | Track title | `album`, `genres`, `mood`, `theme`, `description`, `listeners`, `playcount` |
| `sensor.musicinfoplus_spotify_similar_artists` | `Keane, Snow Patrol, …` | `artists` (name and link), `names` |
| `sensor.musicinfoplus_spotify_artist_origin` | Where they're from | `formed`, `ended`, `label`, `website`, `wikipedia_url`, `lastfm_url`, `listeners` |
| `sensor.musicinfoplus_spotify_music_video` | YouTube link to the music video, or a YouTube search for it if none was found | `found`, `video_id`, `url`, `embed_url`, `thumbnail`, `title`, `channel`, `source`, `search_url` |
| `sensor.musicinfoplus_spotify_lyrics` | `synced`, `plain`, `instrumental` or `not_found` | `text` (plain lyrics), `synced` (LRC format), `lines` (list of `time` in seconds and `text`) |
| `sensor.musicinfoplus_spotify_lyrics_line` | The line being sung right now | `previous_line`, `next_line`, `line_index`, `line_count`, `position` |

### Images

| Entity | Picture |
|---|---|
| `image.musicinfoplus_spotify_artist_photo` | Artist portrait |
| `image.musicinfoplus_spotify_artist_fanart` | Wide background artwork |
| `image.musicinfoplus_spotify_artist_logo` | Band logo (transparent PNG) |
| `image.musicinfoplus_spotify_artist_image_1` to `_4` | Up to four more photos of the artist. Any without a photo show as unavailable |
| `image.musicinfoplus_spotify_music_video_thumbnail` | Thumbnail of the music video |

Each image entity also has a `url` attribute with the original web address, for cards that want a plain link instead of an entity.

The info stays on the last artist while the player is paused or idle, unless you turn on **Clear info when nothing is playing**.

## Podcasts, TV, movies and YouTube

The same entities are used for everything, so one card works whatever is playing. The entity names come from music, but here's what each holds for the other kinds:

| Entity | Podcast | TV show | Movie | YouTube |
|---|---|---|---|---|
| Artist | Podcast name | Show name | Movie title | Channel |
| Track info | Episode (date, length) | Episode (season, number, air date) | Movie (runtime, rating) | Video (date, views) |
| Artist bio | About the podcast | About the show | Overview | About the channel |
| Genre | Podcast categories | Genres | Genres | Video tags |
| Artist origin | Publisher, country | Network, country, cast, IMDb | Studio, country, director, cast, IMDb | Channel link |
| Similar artists | – | Recommendations (TMDB) | Recommendations (TMDB) | – |
| Artist photo | Podcast cover | Poster | Poster | Channel picture (with YouTube key) or thumbnail |
| Artist fanart | Episode artwork | Backdrop | Backdrop | Video thumbnail |
| Artist logo | – | Show logo (TMDB) | Movie logo (TMDB) | – |
| Music video | – | Trailer (TMDB), or a trailer search | Trailer (TMDB), or a trailer search | The video itself |
| Lyrics | – | – | – | – |

How it tells them apart: the player's content type (`podcast`, `tvshow`, `episode`, `movie`, `video`), whether it reports a series name, and the app. Apps are recognised by their name or their Android package name (`com.netflix.ninja`, `au.com.stan.and` and so on), and the app decides even when the player reports the wrong content type, as iPhones and iPads often do:

- **Video apps:** Netflix, Disney+, Prime Video, Stan, Binge, Kayo, Foxtel, Apple TV, Max, Paramount+, Hulu, Peacock, ABC iview, SBS On Demand, 9Now, 7plus, 10 Play, BritBox, Crunchyroll, Dropout, Stremio, Plex, Infuse, Jellyfin, Emby, Kodi, VLC, Tubi, MUBI, Shudder, Acorn TV, hayu, DocPlay, Kanopy, Beamafilm, Pluto TV, CuriosityStream, Nebula, BBC iPlayer, ITVX, Channel 4, NOW, SkyShowtime and Crave
- **YouTube apps:** YouTube, SmartTube, TizenTube, NewPipe, Grayjay (YouTube Music counts as music)
- **Podcast apps:** Apple Podcasts, Pocket Casts, Overcast, Castbox, Castro, Podbean, AntennaPod, Player FM, Podcast Addict

For video apps, the app's name is removed from the title (`Netflix - Show`, `Show | Prime Video`), and the season and episode are read from the title, album or artist, written as `S1:E1 “Name”`, `S01E01 - Name`, `S1 E1`, `2x05` or `Season 1, Episode 2: Name`. Some apps put the episode name in the title and the show in the artist; MusicInfoPlus tries both ways round and keeps whichever matches a real show. Without any episode details it tries the show first, then a movie. The media type sensor's `app` attribute gives the app's proper name.

A few things to know:

- **It can only look up what the player reports.** Kodi, Plex, Jellyfin, Emby and the Apple TV integration usually report the show, season, episode or movie title, and so do iPhones and iPads (through a Bluetooth now-playing bridge, for example). Google TV and Android TV devices, through the Android TV Remote or ADB integrations, only report which app is open, with no title, so there's nothing to look up.
- **Private podcast feeds** (ad-free, bonus or subscriber feeds) often add text such as `(AD-FREE)` or `— Private to …` to the show name. This is removed before searching and never sent anywhere.
- **Some players keep reporting `podcast`** after switching to music. If no podcast by that name exists, MusicInfoPlus looks it up as music instead.
- **Movies need a TMDB key** for full details. Without one, a movie gets its Wikipedia summary and picture. TV works without any key (via TVmaze), but a TMDB key adds logos, backdrops, trailers and recommendations.

### Getting a TMDB key (optional, free)

1. Sign up at <https://www.themoviedb.org/signup>
2. Go to **Settings → API**, request an API key for personal use
3. Copy either the **API Key** or the **API Read Access Token** (both work) into MusicInfoPlus's options

## Using it in other cards

Picture card showing the artist photo:

```yaml
type: picture-entity
entity: image.musicinfoplus_spotify_artist_image_1
show_state: false
show_name: false
```

Markdown card with the bio and genres:

```yaml
type: markdown
content: >
  ## {{ states('sensor.musicinfoplus_spotify_artist') }}
  *{{ state_attr('sensor.musicinfoplus_spotify_genre', 'all_genres') | join(' · ') }}*

  {{ state_attr('sensor.musicinfoplus_spotify_artist_bio', 'summary') }}
```

Background image for any card that takes a URL (e.g. via card-mod or a picture-elements card):

```jinja
{{ state_attr('image.musicinfoplus_spotify_artist_fanart', 'url') }}
```

Link that opens the music video:

```yaml
type: markdown
content: >
  [▶ Watch the video]({{ states('sensor.musicinfoplus_spotify_music_video') }})
```

Karaoke-style line with the next one underneath:

```yaml
type: markdown
content: >
  ### {{ states('sensor.musicinfoplus_spotify_lyrics_line') }}
  {{ state_attr('sensor.musicinfoplus_spotify_lyrics_line', 'next_line') }}
```

Template sensor for the main genre only when it's rock:

```jinja
{{ 'rock' in states('sensor.musicinfoplus_spotify_genre') | lower }}
```

## The MusicInfoPlus card

The integration loads its own card automatically, so you don't need to install anything else:

```yaml
type: custom:musicinfoplus-card
entity: media_player.spotify
```

When the integration is set up for that player, the card reads from its sensors. If you use the card without the integration, it looks things up in the browser instead.

Card options (all optional except `entity`):

```yaml
show_photo: true
show_genres: true
show_bio: true
show_gallery: true
show_similar: true
show_details: true
show_track_info: true
bio_lines: 5            # lines shown before "Read more"
hide_when_idle: false
info_entity: sensor.musicinfoplus_spotify_artist   # only needed if auto-detection picks the wrong one
use_integration: true   # false = always look up in the browser
```

## Install

### HACS

1. HACS → ⋮ → **Custom repositories**
2. Add `https://github.com/wayj84/musicinfoplus`, type **Integration**
3. Install **MusicInfoPlus** and restart Home Assistant
4. Settings → Devices & services → **Add integration** → **MusicInfoPlus**, then pick your media player

Add it again for each media player you want info for.

### Manual

Copy `custom_components/musicinfoplus` into your `config/custom_components` folder, restart, then add the integration as above.

## Options

| Option | What it does |
|---|---|
| Last.fm API key | Optional. Adds similar artists, track tags, listener counts and better coverage of lesser-known artists. Get one free at <https://www.last.fm/api/account/create>. You only need the **API key**, not the shared secret. |
| TheAudioDB API key | Leave as `123` for the free shared key, or use your own Patreon key for higher limits. |
| TMDB API key | Optional. For movies and better TV info. See [Getting a TMDB key](#getting-a-tmdb-key-optional-free). |
| YouTube API key | Optional. Finds the music video on YouTube when TheAudioDB doesn't have it. See [Music videos](#music-videos). |
| Wait after a track change | How long to wait before looking up a new track (default 0.5 seconds), so skipping through a playlist doesn't look up every track. Raise it if a player sends the artist and title separately and you briefly see mismatched info. |
| Look up lyrics | Adds the lyrics and lyrics line entities. Turn off if you don't want them. |
| Clear info when nothing is playing | Empties the sensors when the player stops, instead of keeping the last artist. |

Change these later from the integration's **Configure** button.

## Where the data comes from

| Source | Key needed? | Used for |
|---|---|---|
| [TheAudioDB](https://www.theaudiodb.com) | No (free shared key `123`) | Photos, fanart, logo, bio, genre, style and mood |
| [MusicBrainz](https://musicbrainz.org) | No | Genres, country, year formed; finds the Wikipedia page |
| [Wikipedia](https://wikipedia.org) | No | Bio and photo when TheAudioDB has none |
| [Last.fm](https://www.last.fm/api) | Optional, free | Track tags, similar artists, listener counts, bio fallback |
| [LRCLIB](https://lrclib.net) | No | Lyrics, including time-synced lyrics |
| [YouTube](https://developers.google.com/youtube/v3) | Optional, free | Music videos; channel pictures and video details for YouTube |
| YouTube oEmbed | No | Title and channel of a YouTube video, when the player reports its ID |
| [Apple Podcasts search](https://performance-partners.apple.com/search-api) | No | Podcasts and episodes |
| The podcast's own feed | No | Podcast and episode descriptions |
| [TVmaze](https://www.tvmaze.com/api) | No | TV shows, episodes, posters, backgrounds and cast |
| [TMDB](https://www.themoviedb.org) | Optional, free | Movies; posters, backdrops, logos, trailers and recommendations for TV |

MusicBrainz and Wikipedia are only asked when TheAudioDB and Last.fm leave gaps. Results are cached for 7 days and kept across restarts, so each artist is looked up about once a week no matter how many devices show it. Lookups wait half a second after a track change (adjustable), so skipping through a playlist doesn't use up the free limits.

The big attributes (full bio, lyrics, photo lists, similar artists) are left out of the recorder so your database doesn't grow.

The lyrics line changes every few seconds while music plays. If you don't want that in your history, add this to `configuration.yaml`:

```yaml
recorder:
  exclude:
    entity_globs:
      - sensor.musicinfoplus_*_lyrics_line
```

The lyrics line follows the player's reported position. Spotify only reports it every 30 seconds or so, so after a skip or seek the line can be off until the next update.

## Music videos

MusicInfoPlus first uses the music video link TheAudioDB has for the track. TheAudioDB's free key may not include video links, so for reliable results add a YouTube API key:

1. Go to <https://console.cloud.google.com>, create a project, and enable **YouTube Data API v3**
2. Under **Credentials**, create an **API key** (you can restrict it to the YouTube Data API)
3. Paste it into MusicInfoPlus's options

A free key allows about 100 YouTube searches a day. Each track is searched at most once a week thanks to the cache, and only when TheAudioDB has no video. MusicInfoPlus prefers results that contain the song title and come from the artist's own or VEVO channel, or are marked as the official video.

Without a key, or when nothing is found, the music video entity holds a YouTube search link for the song instead, so a link or button using it always opens something useful.

## How it matches names

Streaming services often add things the music databases don't know about, so names are tidied before lookup:

- `Song (feat. Someone)`, `Song - 2011 Remaster`, `Song (Live)` → `Song`
- `Artist A feat. Artist B`, `Artist A, Artist B`, `Artist A x Artist B` → tries the full name, then `Artist A`
- `Simon & Garfunkel` is tried whole first, so duos still match

## Actions

`musicinfoplus.refresh` looks up the current tracks again. Set `clear_cache: true` to forget everything and fetch fresh info.

## Credits

TV and movie information and images come from [TMDB](https://www.themoviedb.org) and [TVmaze](https://www.tvmaze.com). This product uses the TMDB API but is not endorsed or certified by TMDB.

## License

MIT
