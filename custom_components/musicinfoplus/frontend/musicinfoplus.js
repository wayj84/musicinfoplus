/*
 * MusicInfoPlus — a lightweight Home Assistant card that takes the artist and
 * track from a media_player entity and adds genre, artist bio, photos,
 * similar artists and other details.
 *
 * Sources (all fetched directly from the browser, no backend needed):
 *   - TheAudioDB  (artist photos, fanart, bio, genre/style/mood, track genre) – free key "123"
 *   - MusicBrainz (genres, country, formed date, link to Wikipedia)          – no key
 *   - Wikipedia   (bio and photo fallback)                                    – no key
 *   - Last.fm     (track tags, bio, similar artists, listener counts)         – optional free key
 *
 * https://github.com/wayj84/musicinfoplus
 */

const MIP_VERSION = "1.4.2";
const CACHE_PREFIX = "musicinfoplus:v1:";
const CACHE_TTL = 7 * 24 * 60 * 60 * 1000; // 7 days
const MISS_TTL = 6 * 60 * 60 * 1000; // retry "not found" after 6 hours
const FETCH_TIMEOUT = 8000;

console.info(
  `%c MUSICINFOPLUS %c v${MIP_VERSION} `,
  "color:#fff;background:#7c4dff;font-weight:700;border-radius:3px 0 0 3px",
  "color:#7c4dff;background:#ede7f6;font-weight:700;border-radius:0 3px 3px 0"
);

/* ------------------------------------------------------------------ */
/* Helpers                                                             */
/* ------------------------------------------------------------------ */

const esc = (s) =>
  String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

const safeUrl = (u) => {
  if (!u || typeof u !== "string") return "";
  const t = u.trim();
  return /^https?:\/\//i.test(t) || (t.startsWith("/") && !t.startsWith("//")) ? t : "";
};

const stripHtml = (s) =>
  String(s ?? "")
    .replace(/<a\b[^>]*>Read more on Last\.fm<\/a>\.?/gi, "")
    .replace(/<[^>]+>/g, "")
    .replace(/&quot;/g, '"')
    .replace(/&amp;/g, "&")
    .replace(/&#39;/g, "'")
    .trim();

const norm = (s) =>
  String(s ?? "")
    .toLowerCase()
    .normalize("NFKD")
    .replace(/[̀-ͯ]/g, "")
    .replace(/^the\s+/, "")
    .replace(/[^a-z0-9]+/g, "");

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

/** Strip "(feat. X)", "- 2011 Remaster", "(Live)" etc. so lookups match. */
function cleanTitle(title) {
  return String(title ?? "")
    .replace(/\s*[([](?:feat\.?|ft\.?|featuring|with)\s[^)\]]*[)\]]/gi, "")
    .replace(/\s*[([][^)\]]*(?:remaster|remix|version|edit|live|mono|stereo|deluxe|bonus)[^)\]]*[)\]]/gi, "")
    .replace(/\s+-\s+[^-]*(?:remaster|version|edit|live|mono|stereo|deluxe|bonus|mix)[^-]*$/i, "")
    .trim();
}

/** "A feat. B", "A, B", "A x B" → ["A feat. B", "A"]. "Simon & Garfunkel" is tried whole first. */
function artistCandidates(artist) {
  const full = String(artist ?? "").trim();
  if (!full) return [];
  const out = [full];
  const primary = full.split(/\s+(?:feat\.?|ft\.?|featuring|with|x|vs\.?)\s+|\s*[,;/]\s*/i)[0].trim();
  if (primary && !out.includes(primary)) out.push(primary);
  const firstOfAmp = primary.split(/\s+&\s+/)[0].trim();
  if (firstOfAmp && !out.includes(firstOfAmp)) out.push(firstOfAmp);
  return out;
}

const JUNK_TAGS = /^(seen live|favou?rites?|my favou?rites?|love|loved|awesome|beautiful|cool|good|great|amazing|best|spotify|under \d+ listeners|albums i own|\d{2,4}s?)$/i;

function mergeGenres(lists, exclude = []) {
  const seen = new Set(exclude.map(norm));
  const out = [];
  for (const list of lists) {
    for (const raw of list || []) {
      const g = String(raw ?? "").trim();
      if (!g || JUNK_TAGS.test(g)) continue;
      const k = norm(g);
      if (!k || seen.has(k)) continue;
      seen.add(k);
      out.push(g.replace(/\b\w/g, (c) => c.toUpperCase()));
    }
  }
  return out;
}

/* ------------------------------------------------------------------ */
/* Cache (memory + localStorage, both best-effort)                     */
/* ------------------------------------------------------------------ */

const memCache = new Map();
const cache = {
  get(key) {
    const k = CACHE_PREFIX + key;
    let entry = memCache.get(k);
    if (!entry) {
      try {
        const raw = window.localStorage.getItem(k);
        if (raw) entry = JSON.parse(raw);
      } catch (_) {
        /* storage unavailable */
      }
    }
    if (!entry) return undefined;
    const ttl = entry.v === null ? MISS_TTL : CACHE_TTL;
    if (Date.now() - entry.t > ttl) return undefined;
    memCache.set(k, entry);
    return entry.v;
  },
  set(key, value) {
    const k = CACHE_PREFIX + key;
    const entry = { t: Date.now(), v: value ?? null };
    memCache.set(k, entry);
    try {
      window.localStorage.setItem(k, JSON.stringify(entry));
    } catch (_) {
      /* quota or storage unavailable – memory cache still works */
    }
  },
  clear() {
    memCache.clear();
    try {
      Object.keys(window.localStorage)
        .filter((k) => k.startsWith(CACHE_PREFIX))
        .forEach((k) => window.localStorage.removeItem(k));
    } catch (_) {
      /* ignore */
    }
  },
};

/** Run fn once per key, sharing in-flight promises between cards. */
const inflight = new Map();
async function cached(key, fn) {
  const hit = cache.get(key);
  if (hit !== undefined) return hit;
  if (inflight.has(key)) return inflight.get(key);
  const p = (async () => {
    try {
      const v = await fn();
      cache.set(key, v);
      return v ?? null;
    } catch (e) {
      // network errors are not cached so they are retried on the next track
      console.debug("[musicinfoplus]", key, e);
      return null;
    } finally {
      inflight.delete(key);
    }
  })();
  inflight.set(key, p);
  return p;
}

async function fetchJson(url) {
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), FETCH_TIMEOUT);
  try {
    const res = await fetch(url, { signal: ctrl.signal, headers: { Accept: "application/json" } });
    if (!res.ok) throw new Error(`HTTP ${res.status} for ${url}`);
    const text = await res.text();
    return text ? JSON.parse(text) : null;
  } finally {
    clearTimeout(timer);
  }
}

/* ------------------------------------------------------------------ */
/* Sources                                                             */
/* ------------------------------------------------------------------ */

const enc = encodeURIComponent;

const AudioDB = {
  base: (key) => `https://www.theaudiodb.com/api/v1/json/${enc(key || "123")}`,
  async artist(name, key) {
    return cached(`adb:artist:${norm(name)}`, async () => {
      const d = await fetchJson(`${this.base(key)}/search.php?s=${enc(name)}`);
      const list = d?.artists || [];
      const a = list.find((x) => norm(x.strArtist) === norm(name)) || null;
      if (!a) return null;
      const pick = (...f) => f.map((k) => safeUrl(a[k])).filter(Boolean);
      return {
        name: a.strArtist,
        mbid: a.strMusicBrainzID || "",
        bio: a.strBiographyEN || "",
        genres: [a.strGenre, a.strStyle].filter(Boolean),
        mood: a.strMood || "",
        formed: a.intFormedYear || a.intBornYear || "",
        disbanded: a.strDisbanded || a.intDiedYear || "",
        country: a.strCountry || "",
        label: a.strLabel || "",
        website: a.strWebsite ? (/^https?:/i.test(a.strWebsite) ? a.strWebsite : `https://${a.strWebsite}`) : "",
        members: a.intMembers || "",
        thumb: safeUrl(a.strArtistThumb),
        logo: safeUrl(a.strArtistLogo),
        fanart: pick("strArtistFanart", "strArtistFanart2", "strArtistFanart3", "strArtistFanart4"),
        extra: pick("strArtistWideThumb", "strArtistCutout", "strArtistClearart"),
      };
    });
  },
  async track(artist, title, key) {
    return cached(`adb:track:${norm(artist)}:${norm(title)}`, async () => {
      const d = await fetchJson(`${this.base(key)}/searchtrack.php?s=${enc(artist)}&t=${enc(title)}`);
      const t = (d?.track || [])[0];
      if (!t) return null;
      return {
        genres: [t.strGenre, t.strStyle].filter(Boolean),
        mood: t.strMood || "",
        theme: t.strTheme || "",
        description: t.strDescriptionEN || "",
        album: t.strAlbum || "",
        thumb: safeUrl(t.strTrackThumb),
      };
    });
  },
};

const LastFM = {
  async call(method, params, key) {
    const qs = Object.entries({ method, api_key: key, format: "json", autocorrect: 1, ...params })
      .map(([k, v]) => `${k}=${enc(v)}`)
      .join("&");
    const d = await fetchJson(`https://ws.audioscrobbler.com/2.0/?${qs}`);
    if (d?.error) return null; // e.g. 6 = not found
    return d;
  },
  async artist(name, key) {
    if (!key) return null;
    return cached(`lfm:artist:${norm(name)}`, async () => {
      const d = await this.call("artist.getinfo", { artist: name }, key);
      const a = d?.artist;
      if (!a) return null;
      return {
        name: a.name,
        url: a.url,
        bio: stripHtml(a.bio?.content || a.bio?.summary),
        tags: (a.tags?.tag || []).map((t) => t.name),
        similar: (a.similar?.artist || []).map((s) => ({ name: s.name, url: s.url })),
        listeners: Number(a.stats?.listeners) || 0,
        playcount: Number(a.stats?.playcount) || 0,
      };
    });
  },
  async track(artist, title, key) {
    if (!key) return null;
    return cached(`lfm:track:${norm(artist)}:${norm(title)}`, async () => {
      const d = await this.call("track.getinfo", { artist, track: title }, key);
      const t = d?.track;
      if (!t) return null;
      return {
        url: t.url,
        tags: (t.toptags?.tag || []).map((x) => x.name),
        album: t.album?.title || "",
        description: stripHtml(t.wiki?.summary),
        listeners: Number(t.listeners) || 0,
        playcount: Number(t.playcount) || 0,
      };
    });
  },
};

/** MusicBrainz asks for ≤1 request/sec per client. */
let mbLast = 0;
async function mbFetch(url) {
  const wait = mbLast + 1100 - Date.now();
  mbLast = Date.now() + Math.max(0, wait);
  if (wait > 0) await sleep(wait);
  return fetchJson(url);
}

const MusicBrainz = {
  async artist(name, mbid) {
    return cached(`mb:artist:${mbid || norm(name)}`, async () => {
      let id = mbid;
      if (!id) {
        const q = enc(`artist:"${name.replace(/"/g, "")}"`);
        const s = await mbFetch(`https://musicbrainz.org/ws/2/artist?query=${q}&fmt=json&limit=3`);
        const hit = (s?.artists || []).find((a) => a.score >= 90 && norm(a.name) === norm(name));
        if (!hit) return null;
        id = hit.id;
      }
      const a = await mbFetch(`https://musicbrainz.org/ws/2/artist/${enc(id)}?inc=genres+tags+url-rels&fmt=json`);
      if (!a) return null;
      const byCount = (x, y) => (y.count || 0) - (x.count || 0);
      const rels = a.relations || [];
      const relUrl = (type) => rels.find((r) => r.type === type)?.url?.resource || "";
      return {
        mbid: id,
        genres: [...(a.genres || [])].sort(byCount).map((g) => g.name),
        tags: [...(a.tags || [])].sort(byCount).map((g) => g.name),
        country: a.area?.name || a.country || "",
        type: a.type || "",
        begin: a["life-span"]?.begin || "",
        ended: a["life-span"]?.ended ? a["life-span"]?.end || "yes" : "",
        disambiguation: a.disambiguation || "",
        wikipedia: relUrl("wikipedia"),
        wikidata: relUrl("wikidata"),
        website: relUrl("official homepage"),
      };
    });
  },
};

const Wikipedia = {
  async summaryForMb(mb) {
    if (!mb) return null;
    return cached(`wiki:${mb.mbid}`, async () => {
      let lang = "en";
      let title = "";
      const wp = mb.wikipedia.match(/^https?:\/\/([a-z-]+)\.wikipedia\.org\/wiki\/(.+)$/i);
      if (wp) {
        lang = wp[1];
        title = decodeURIComponent(wp[2]);
      } else if (mb.wikidata) {
        const q = mb.wikidata.split("/").pop();
        const d = await fetchJson(
          `https://www.wikidata.org/w/api.php?action=wbgetentities&ids=${enc(q)}&props=sitelinks&sitefilter=enwiki&format=json&origin=*`
        );
        title = d?.entities?.[q]?.sitelinks?.enwiki?.title || "";
      }
      if (!title) return null;
      const s = await fetchJson(
        `https://${lang}.wikipedia.org/api/rest_v1/page/summary/${enc(title.replace(/ /g, "_"))}`
      );
      if (!s || s.type === "disambiguation") return null;
      return {
        extract: s.extract || "",
        image: safeUrl(s.originalimage?.source || s.thumbnail?.source),
        url: s.content_urls?.desktop?.page || "",
      };
    });
  },
};

/* ------------------------------------------------------------------ */
/* Lookup orchestration                                                */
/* ------------------------------------------------------------------ */

async function lookup(artistRaw, titleRaw, cfg) {
  const title = cleanTitle(titleRaw);
  const candidates = artistCandidates(artistRaw);
  const lfmKey = cfg.lastfm_api_key;
  const adbKey = cfg.audiodb_api_key || "123";

  // Prefer the first name TheAudioDB knows (it has the photos); otherwise the
  // first one Last.fm knows, then give TheAudioDB Last.fm's corrected spelling.
  let artistName = candidates[0];
  let adb = null;
  let lfmA = null;
  let lfmFirst = null;
  for (const c of candidates) {
    const [a, l] = await Promise.all([AudioDB.artist(c, adbKey), LastFM.artist(c, lfmKey)]);
    if (l && !lfmFirst) lfmFirst = { name: c, data: l };
    if (a) {
      artistName = c;
      adb = a;
      lfmA = l;
      break;
    }
  }
  if (!adb && lfmFirst) {
    artistName = lfmFirst.data.name || lfmFirst.name;
    lfmA = lfmFirst.data;
    if (norm(artistName) !== norm(lfmFirst.name)) adb = await AudioDB.artist(artistName, adbKey);
  }

  const [adbT, lfmT] = title
    ? await Promise.all([AudioDB.track(artistName, title, adbKey), LastFM.track(artistName, title, lfmKey)])
    : [null, null];

  // MusicBrainz + Wikipedia only when the faster sources left gaps.
  let mb = null;
  let wiki = null;
  const needBio = !adb?.bio && !lfmA?.bio;
  const needPhoto = !adb?.thumb && !(adb?.fanart || []).length;
  const needGenre = !(adb?.genres || []).length && !(lfmA?.tags || []).length;
  if (needBio || needPhoto || needGenre) {
    mb = await MusicBrainz.artist(adb?.name || lfmA?.name || artistName, adb?.mbid);
    if (mb && (needBio || needPhoto)) wiki = await Wikipedia.summaryForMb(mb);
  }

  const name = adb?.name || lfmA?.name || artistName;
  const bioSrc = adb?.bio
    ? { text: adb.bio, source: "TheAudioDB", url: "" }
    : lfmA?.bio
    ? { text: lfmA.bio, source: "Last.fm", url: lfmA.url }
    : wiki?.extract
    ? { text: wiki.extract, source: "Wikipedia", url: wiki.url }
    : null;

  const photos = [adb?.thumb, ...(adb?.fanart || []), ...(adb?.extra || []), wiki?.image].filter(Boolean);
  const exclude = [name, artistRaw];

  return {
    artist: {
      name,
      photo: adb?.thumb || wiki?.image || "",
      background: (adb?.fanart || [])[0] || (adb?.extra || [])[0] || "",
      logo: adb?.logo || "",
      photos: [...new Set(photos)],
      bio: bioSrc,
      genres: mergeGenres([adb?.genres, mb?.genres, lfmA?.tags?.slice(0, 6), mb?.tags?.slice(0, 4)], exclude).slice(0, 8),
      mood: adb?.mood || "",
      formed: adb?.formed || (mb?.begin || "").slice(0, 4),
      ended: adb?.disbanded || (mb?.ended ? (mb.ended === "yes" ? "yes" : mb.ended.slice(0, 4)) : ""),
      country: adb?.country || mb?.country || "",
      label: adb?.label || "",
      website: safeUrl(adb?.website || mb?.website),
      similar: (lfmA?.similar || []).slice(0, 8),
      listeners: lfmA?.listeners || 0,
      lastfmUrl: safeUrl(lfmA?.url),
      wikiUrl: safeUrl(wiki?.url),
    },
    track: {
      title,
      genres: mergeGenres([adbT?.genres, lfmT?.tags?.slice(0, 6)], exclude).slice(0, 6),
      mood: adbT?.mood || "",
      theme: adbT?.theme || "",
      description: adbT?.description || lfmT?.description || "",
      album: adbT?.album || lfmT?.album || "",
      listeners: lfmT?.listeners || 0,
      playcount: lfmT?.playcount || 0,
      lastfmUrl: safeUrl(lfmT?.url),
    },
  };
}

/** Wording that changes with the kind of media. */
const LABELS = {
  music: { about: "About this track", similar: "Similar artists", formed: "Formed", label: "Label", listeners: "Listeners" },
  podcast: { about: "About this episode", similar: "Similar", formed: "Started", label: "Publisher", listeners: "Listeners" },
  tv: { about: "About this episode", similar: "You might also like", formed: "Premiered", label: "Network", listeners: "Viewers" },
  movie: { about: "Tagline", similar: "You might also like", formed: "Released", label: "Studio", listeners: "Viewers" },
  youtube: { about: "About this video", similar: "Similar", formed: "Published", label: "Channel", listeners: "Subscribers" },
  video: { about: "About this", similar: "You might also like", formed: "Released", label: "Studio", listeners: "Viewers" },
};

const fmtRuntime = (m) => (m ? (m >= 60 ? `${Math.floor(m / 60)}h ${m % 60}m` : `${m} min`) : "");

/** Turn the integration's artist sensor attributes into the card's info shape. */
function infoFromAttributes(a) {
  const list = (x) => (Array.isArray(x) ? x : []);
  return {
    artist: {
      name: a.artist || a.media_artist || "",
      photo: safeUrl(a.artist_photo),
      background: safeUrl(a.artist_background),
      logo: safeUrl(a.artist_logo),
      photos: list(a.artist_photos).map(safeUrl).filter(Boolean),
      bio: a.bio ? { text: a.bio, source: a.bio_source || "", url: a.bio_url || "" } : null,
      genres: list(a.genres),
      mood: a.mood || "",
      formed: a.formed || "",
      ended: a.ended || "",
      country: a.country || "",
      label: a.label || "",
      website: safeUrl(a.website),
      similar: list(a.similar_artists),
      listeners: a.listeners || 0,
      lastfmUrl: safeUrl(a.lastfm_url),
      wikiUrl: safeUrl(a.wikipedia_url),
      imdbUrl: safeUrl(a.imdb_url),
      tmdbUrl: safeUrl(a.tmdb_url),
      tvmazeUrl: safeUrl(a.tvmaze_url),
      podcastUrl: safeUrl(a.apple_podcasts_url),
      videoUrl: safeUrl(a.music_video_url),
    },
    kind: a.media_kind || "music",
    track: {
      season: a.season ?? null,
      episode: a.episode ?? null,
      airDate: a.air_date || "",
      runtime: a.runtime || null,
      rating: a.rating || null,
      views: a.views || null,
      cast: list(a.cast),
      director: a.director || "",
      title: a.track || "",
      genres: list(a.track_genres),
      mood: a.track_mood || "",
      theme: a.track_theme || "",
      description: a.track_description || "",
      album: a.album || "",
      listeners: a.track_listeners || 0,
      playcount: a.track_playcount || 0,
      lastfmUrl: safeUrl(a.track_lastfm_url),
    },
  };
}

/* ------------------------------------------------------------------ */
/* Card                                                                */
/* ------------------------------------------------------------------ */

const DEFAULTS = {
  show_photo: true,
  show_genres: true,
  show_bio: true,
  show_gallery: true,
  show_similar: true,
  show_details: true,
  show_track_info: true,
  bio_lines: 5,
  hide_when_idle: false,
  audiodb_api_key: "123",
};

const fmtNum = (n) =>
  n >= 1e6 ? `${(n / 1e6).toFixed(n >= 1e7 ? 0 : 1)}M` : n >= 1e3 ? `${Math.round(n / 1e3)}K` : String(n || "");

class MusicInfoPlusCard extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._key = null;
    this._info = null;
    this._loading = false;
    this._req = 0;
    this._bioOpen = false;
    this._lightbox = null;
  }

  setConfig(config) {
    if (!config || !config.entity) throw new Error("musicinfoplus: please set an `entity` (a media_player).");
    if (!String(config.entity).startsWith("media_player."))
      throw new Error("musicinfoplus: `entity` must be a media_player entity.");
    const prevKeys = [this._config?.lastfm_api_key, this._config?.audiodb_api_key].join("|");
    this._config = { ...DEFAULTS, ...config };
    const newKeys = [this._config.lastfm_api_key, this._config.audiodb_api_key].join("|");
    if (prevKeys !== newKeys) this._key = undefined; // refetch with the new keys
    this._viewKey = undefined;
    if (this._hass) this.hass = this._hass;
    else this._render();
  }

  set hass(hass) {
    this._hass = hass;
    const st = hass?.states?.[this._config?.entity];
    const a = st?.attributes || {};
    const artist = a.media_artist || a.media_album_artist || "";
    const title = a.media_title || "";
    const active = st && !["off", "idle", "standby", "unavailable", "unknown"].includes(st.state) && (artist || title);

    // If the MusicInfoPlus integration is set up for this player, use its
    // sensor instead of looking things up in the browser. Only the integration
    // handles podcasts, TV, movies and YouTube; in the browser it's music only.
    const sensor = this._findSensor(hass);
    const lookupKey = active && (artist || (sensor && title)) ? `${artist.trim()}|${title.trim()}` : null;
    const sa = sensor?.attributes;
    const sensorKey = sa ? `${sa.media_artist}|${sa.media_title}` : null;
    const viewKey = [st?.state, artist, title, a.media_album_name, a.entity_picture, sensor?.last_updated].join("|");

    if (lookupKey !== this._key) {
      this._key = lookupKey;
      this._info = null;
      this._bioOpen = false;
      this._lightbox = null;
      this._sensorStamp = null;
      clearTimeout(this._timer);
      this._req++;
      this._loading = !!lookupKey;
      if (lookupKey && !sensor) this._schedule(artist, title);
    }
    if (sensor && lookupKey) {
      if (sensorKey === lookupKey) {
        if (this._sensorStamp !== sensor.last_updated) {
          this._sensorStamp = sensor.last_updated;
          this._info = infoFromAttributes(sa);
          this._loading = false;
        }
      } else {
        this._loading = true; // integration hasn't caught up with the new track yet
      }
    }
    if (viewKey !== this._viewKey) {
      this._viewKey = viewKey;
      this._render();
    }
  }

  _findSensor(hass) {
    const c = this._config;
    if (c.use_integration === false || !hass?.states) return null;
    if (c.info_entity) return hass.states[c.info_entity] || null;
    const cachedId = this._sensorId;
    if (cachedId && hass.states[cachedId]?.attributes?.source_entity === c.entity) return hass.states[cachedId];
    const found = Object.entries(hass.states).find(
      ([id, s]) =>
        id.startsWith("sensor.") &&
        s?.attributes?.musicinfoplus_version &&
        s.attributes.source_entity === c.entity &&
        Array.isArray(s.attributes.artist_photos)
    );
    this._sensorId = found?.[0];
    return found?.[1] || null;
  }

  _schedule(artist, title) {
    clearTimeout(this._timer);
    const req = ++this._req;
    this._loading = true;
    // short debounce so skipping through tracks doesn't fire a lookup for each one
    this._timer = setTimeout(async () => {
      try {
        const info = await lookup(artist, title, this._config);
        if (req !== this._req) return;
        this._info = info;
      } catch (e) {
        console.warn("[musicinfoplus] lookup failed", e);
      } finally {
        if (req === this._req) {
          this._loading = false;
          this._render();
        }
      }
    }, 700);
  }

  getCardSize() {
    return this._info ? 8 : 3;
  }

  getGridOptions() {
    return { columns: 12, min_columns: 6, rows: "auto" };
  }

  static getStubConfig(hass) {
    const ent = Object.keys(hass?.states || {}).find((e) => e.startsWith("media_player.")) || "media_player.example";
    return { entity: ent };
  }

  static getConfigForm() {
    const labels = {
      entity: "Media player",
      lastfm_api_key: "Last.fm API key (optional – adds track tags & similar artists)",
      audiodb_api_key: "TheAudioDB API key (optional – default 123)",
      show_photo: "Artist photo",
      show_genres: "Genres",
      show_bio: "Biography",
      show_gallery: "Photo gallery",
      show_similar: "Similar artists",
      show_details: "Details",
      show_track_info: "Track info",
      bio_lines: "Bio lines before 'more'",
      hide_when_idle: "Hide card when nothing is playing",
    };
    const bool = (name) => ({ name, selector: { boolean: {} } });
    return {
      schema: [
        { name: "entity", required: true, selector: { entity: { domain: "media_player" } } },
        { name: "lastfm_api_key", selector: { text: {} } },
        { name: "audiodb_api_key", selector: { text: {} } },
        {
          type: "grid",
          name: "",
          schema: [
            bool("show_photo"),
            bool("show_genres"),
            bool("show_bio"),
            bool("show_gallery"),
            bool("show_similar"),
            bool("show_details"),
            bool("show_track_info"),
            bool("hide_when_idle"),
          ],
        },
        { name: "bio_lines", selector: { number: { min: 1, max: 40, mode: "box" } } },
      ],
      computeLabel: (s) => labels[s.name] || s.name,
    };
  }

  /* ---------------- rendering ---------------- */

  _render() {
    if (!this._config) return;
    const c = this._config;
    const st = this._hass?.states?.[c.entity];
    const a = st?.attributes || {};
    const artist = a.media_artist || a.media_album_artist || "";
    const title = a.media_title || "";

    if (!this._key) {
      if (c.hide_when_idle) {
        this.style.display = "none";
        this.shadowRoot.innerHTML = "";
        return;
      }
      this.style.display = "";
      this.shadowRoot.innerHTML = `${STYLE}<ha-card><div class="empty">
        <ha-icon icon="mdi:music-note-off"></ha-icon>
        <span>${st ? "Nothing playing" : `Entity not found: ${esc(c.entity)}`}</span></div></ha-card>`;
      return;
    }
    this.style.display = "";

    const info = this._info;
    const ar = info?.artist;
    const tr = info?.track;
    const kind = info?.kind || "music";
    const L = LABELS[kind] || LABELS.music;
    const albumArt = safeUrl(a.entity_picture);
    const bg = ar?.background || albumArt;
    const photo = (c.show_photo && (ar?.photo || albumArt)) || "";
    let heroTitle = title;
    let heroSub = artist;
    let album = a.media_album_name || tr?.album || "";
    if (info && kind !== "music") {
      heroTitle = tr.title || title || ar.name;
      heroSub = ar.name && ar.name !== heroTitle ? ar.name : "";
      const se =
        tr.season != null && tr.episode != null
          ? `S${String(tr.season).padStart(2, "0")}E${String(tr.episode).padStart(2, "0")}`
          : tr.season != null ? `Season ${tr.season}` : "";
      album = [se, tr.airDate, fmtRuntime(tr.runtime)].filter(Boolean).join(" · ");
    }

    const chips = (list, cls = "") =>
      list.map((g) => `<span class="chip ${cls}">${esc(g)}</span>`).join("");

    let body = "";

    if (this._loading && !info) {
      body += `<div class="loading"><ha-icon icon="mdi:loading" class="spin"></ha-icon> Looking up ${esc(artist || title)}…</div>`;
    }

    if (info) {
      // Genres
      if (c.show_genres) {
        const tg = tr.genres;
        const ag = ar.genres.filter((g) => !tg.some((t) => norm(t) === norm(g)));
        const moods = [tr.mood, ar.mood].filter(Boolean);
        if (tg.length || ag.length || moods.length) {
          body += `<div class="section chips">${chips(tg, "track")}${chips(ag)}${chips([...new Set(moods)], "mood")}</div>`;
        }
      }

      // Track info
      const meta = [
        tr.theme && `Theme: ${esc(tr.theme)}`,
        tr.rating && `★ ${esc(tr.rating)}`,
        tr.director && `Directed by ${esc(tr.director)}`,
        tr.views && `${fmtNum(tr.views)} views`,
        tr.listeners && `${fmtNum(tr.listeners)} listeners`,
        tr.playcount && `${fmtNum(tr.playcount)} plays`,
      ].filter(Boolean);
      if (c.show_track_info && (tr.description || meta.length)) {
        body += `<div class="section"><div class="label">${L.about}</div>`;
        if (tr.description) body += `<p class="text small">${esc(tr.description)}</p>`;
        if (meta.length) body += `<div class="meta">${meta.join(" · ")}</div>`;
        body += `</div>`;
      }

      // Bio
      if (c.show_bio && ar.bio?.text) {
        const paras = ar.bio.text
          .split(/\n\s*\n|\r\n\r\n/)
          .map((p) => p.trim())
          .filter(Boolean)
          .map((p) => `<p>${esc(p)}</p>`)
          .join("");
        body += `<div class="section"><div class="label">About ${esc(ar.name)}</div>
          <div class="text bio ${this._bioOpen ? "open" : ""}" style="--lines:${Number(c.bio_lines) || 5}">${paras}</div>
          <div class="bio-foot"><button class="link" data-act="bio">${this._bioOpen ? "Show less" : "Read more"}</button>
          <span class="src">Source: ${ar.bio.url ? `<a href="${esc(safeUrl(ar.bio.url))}" target="_blank" rel="noopener">${esc(ar.bio.source)}</a>` : esc(ar.bio.source)}</span></div></div>`;
      }

      // Gallery
      if (c.show_gallery && ar.photos.length > 1) {
        body += `<div class="section"><div class="label">Photos</div><div class="gallery">${ar.photos
          .map((p, i) => `<img loading="lazy" src="${esc(p)}" data-act="photo" data-i="${i}" alt="${esc(ar.name)} photo ${i + 1}">`)
          .join("")}</div></div>`;
      }

      // Details
      if (c.show_details) {
        const rows = [
          [L.formed, ar.formed ? `${esc(ar.formed)}${ar.ended && ar.ended !== "yes" ? ` – ${esc(ar.ended)}` : ar.ended ? " (disbanded)" : ""}` : ""],
          ["From", esc(ar.country)],
          [L.label, esc(ar.label)],
          [L.listeners, ar.listeners ? fmtNum(ar.listeners) : ""],
          ["Starring", esc((tr.cast || []).slice(0, 4).join(", "))],
        ].filter(([, v]) => v);
        const links = [
          ar.website && `<a href="${esc(ar.website)}" target="_blank" rel="noopener"><ha-icon icon="mdi:web"></ha-icon>Website</a>`,
          ar.wikiUrl && `<a href="${esc(ar.wikiUrl)}" target="_blank" rel="noopener"><ha-icon icon="mdi:wikipedia"></ha-icon>Wikipedia</a>`,
          ar.lastfmUrl && `<a href="${esc(ar.lastfmUrl)}" target="_blank" rel="noopener"><ha-icon icon="mdi:lastpass"></ha-icon>Last.fm</a>`,
          ar.imdbUrl && `<a href="${esc(ar.imdbUrl)}" target="_blank" rel="noopener"><ha-icon icon="mdi:movie-open"></ha-icon>IMDb</a>`,
          ar.tmdbUrl && `<a href="${esc(ar.tmdbUrl)}" target="_blank" rel="noopener"><ha-icon icon="mdi:filmstrip"></ha-icon>TMDB</a>`,
          ar.tvmazeUrl && `<a href="${esc(ar.tvmazeUrl)}" target="_blank" rel="noopener"><ha-icon icon="mdi:television-classic"></ha-icon>TVmaze</a>`,
          ar.podcastUrl && `<a href="${esc(ar.podcastUrl)}" target="_blank" rel="noopener"><ha-icon icon="mdi:podcast"></ha-icon>Apple Podcasts</a>`,
          ar.videoUrl && kind !== "music" && `<a href="${esc(ar.videoUrl)}" target="_blank" rel="noopener"><ha-icon icon="mdi:youtube"></ha-icon>${kind === "youtube" ? "YouTube" : "Trailer"}</a>`,
        ].filter(Boolean);
        if (rows.length || links.length) {
          body += `<div class="section"><div class="details">${rows
            .map(([k, v]) => `<div><span class="k">${k}</span><span class="v">${v}</span></div>`)
            .join("")}</div>${links.length ? `<div class="links">${links.join("")}</div>` : ""}</div>`;
        }
      }

      // Similar artists
      if (c.show_similar && ar.similar.length) {
        body += `<div class="section"><div class="label">${L.similar}</div><div class="chips">${ar.similar
          .map((s) =>
            safeUrl(s.url)
              ? `<a class="chip similar" href="${esc(safeUrl(s.url))}" target="_blank" rel="noopener">${esc(s.name)}</a>`
              : `<span class="chip similar">${esc(s.name)}</span>`
          )
          .join("")}</div></div>`;
      }

      if (!body) body = `<div class="loading">No extra info found for ${esc(artist)}.</div>`;
    }

    const lb =
      this._lightbox !== null && ar?.photos?.[this._lightbox]
        ? `<div class="lightbox" data-act="close"><img src="${esc(ar.photos[this._lightbox])}" alt=""></div>`
        : "";

    this.shadowRoot.innerHTML = `${STYLE}<ha-card>
      <div class="hero" ${bg ? `style="--bg:url('${esc(bg).replace(/'/g, "%27")}')"` : ""}>
        <div class="hero-inner">
          ${photo ? `<img class="photo ${kind === "tv" || kind === "movie" || kind === "video" ? "poster" : kind === "music" ? "" : "square"}" src="${esc(photo)}" alt="${esc(ar?.name || artist)}">` : ""}
          <div class="titles">
            ${ar?.logo ? `<img class="logo" src="${esc(ar.logo)}" alt="${esc(ar.name)}">` : ""}
            <div class="track">${esc(heroTitle)}</div>
            ${heroSub ? `<div class="artist">${esc(heroSub)}</div>` : ""}
            ${album ? `<div class="album">${esc(album)}</div>` : ""}
          </div>
          ${albumArt && photo !== albumArt ? `<img class="art" src="${esc(albumArt)}" alt="Album art">` : ""}
        </div>
      </div>
      <div class="body">${body}</div>
      ${lb}
    </ha-card>`;

    this.shadowRoot.querySelectorAll("[data-act]").forEach((el) =>
      el.addEventListener("click", (ev) => {
        const act = el.dataset.act;
        if (act === "bio") this._bioOpen = !this._bioOpen;
        else if (act === "photo") this._lightbox = Number(el.dataset.i);
        else if (act === "close") this._lightbox = null;
        ev.stopPropagation();
        this._render();
      })
    );
  }
}

const STYLE = `<style>
  :host { display:block; }
  ha-card { overflow:hidden; position:relative; }
  .empty, .loading { display:flex; align-items:center; gap:10px; padding:16px; color:var(--secondary-text-color); }
  .spin { animation: spin 1s linear infinite; }
  @keyframes spin { to { transform: rotate(360deg); } }

  .hero { position:relative; background: var(--secondary-background-color); }
  .hero::before { content:""; position:absolute; inset:0; background-image:var(--bg, none);
    background-size:cover; background-position:center 25%; filter: blur(0px); opacity:.55; }
  .hero::after { content:""; position:absolute; inset:0;
    background: linear-gradient(180deg, rgba(0,0,0,.15) 0%, rgba(0,0,0,.65) 100%); }
  .hero-inner { position:relative; z-index:1; display:flex; align-items:flex-end; gap:14px;
    padding: 56px 16px 16px; color:#fff; }
  .photo { width:96px; height:96px; border-radius:50%; object-fit:cover; flex:none;
    box-shadow:0 2px 12px rgba(0,0,0,.5); border:2px solid rgba(255,255,255,.8); background:#222; }
  .photo.square { border-radius:10px; }
  .photo.poster { border-radius:6px; width:84px; height:124px; }
  .art { width:64px; height:64px; border-radius:6px; object-fit:cover; flex:none; margin-left:auto;
    box-shadow:0 2px 8px rgba(0,0,0,.5); }
  .titles { min-width:0; flex:1; }
  .logo { max-height:42px; max-width:180px; display:block; margin-bottom:6px; filter: drop-shadow(0 1px 3px rgba(0,0,0,.6)); }
  .track { font-size:1.35em; font-weight:600; line-height:1.2; text-shadow:0 1px 3px rgba(0,0,0,.6); }
  .artist { font-size:1.05em; opacity:.95; margin-top:2px; }
  .album { font-size:.9em; opacity:.75; margin-top:2px; }
  .track, .artist, .album { overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }

  .body { padding: 4px 16px 12px; }
  .section { padding: 10px 0; border-bottom: 1px solid var(--divider-color); }
  .section:last-child { border-bottom:none; }
  .label { font-size:.78em; text-transform:uppercase; letter-spacing:.06em; color:var(--secondary-text-color); margin-bottom:6px; font-weight:600; }
  .chips { display:flex; flex-wrap:wrap; gap:6px; }
  .chip { font-size:.82em; padding:3px 10px; border-radius:12px; text-decoration:none;
    background: rgba(var(--rgb-primary-color, 3,169,244), .14); color: var(--primary-text-color); }
  .chip.track { background: var(--primary-color); color: var(--text-primary-color, #fff); }
  .chip.mood { background: rgba(var(--rgb-accent-color, 255,152,0), .2); font-style: italic; }
  .chip.similar { background: var(--secondary-background-color); border:1px solid var(--divider-color); }
  a.chip.similar:hover { border-color: var(--primary-color); }

  .text { color: var(--primary-text-color); line-height:1.5; font-size:.92em; }
  .text p { margin: 0 0 .6em; }
  .text.small { font-size:.88em; margin:0; }
  .bio:not(.open) { display:-webkit-box; -webkit-box-orient:vertical; -webkit-line-clamp: var(--lines); overflow:hidden; }
  .bio:not(.open) p { display:inline; }
  .bio:not(.open) p + p::before { content:" "; }
  .bio-foot { display:flex; justify-content:space-between; align-items:center; margin-top:4px; font-size:.8em; }
  .src { color: var(--secondary-text-color); }
  .src a { color: inherit; }
  button.link { background:none; border:none; padding:0; color:var(--primary-color); cursor:pointer; font:inherit; font-weight:600; }
  .meta { font-size:.8em; color: var(--secondary-text-color); margin-top:4px; }

  .gallery { display:flex; gap:8px; overflow-x:auto; padding-bottom:4px; scroll-snap-type:x mandatory; }
  .gallery img { height:96px; border-radius:6px; object-fit:cover; cursor:zoom-in; scroll-snap-align:start; flex:none; background: var(--secondary-background-color); }

  .details { display:grid; grid-template-columns: repeat(auto-fill, minmax(130px, 1fr)); gap:8px 16px; }
  .details .k { display:block; font-size:.75em; color: var(--secondary-text-color); }
  .details .v { font-size:.92em; }
  .links { display:flex; gap:14px; margin-top:10px; flex-wrap:wrap; }
  .links a { display:flex; align-items:center; gap:4px; color: var(--primary-color); text-decoration:none; font-size:.88em; }
  .links ha-icon { --mdc-icon-size: 18px; }

  .lightbox { position:absolute; inset:0; z-index:5; background:rgba(0,0,0,.88); display:flex; align-items:center; justify-content:center; cursor:zoom-out; }
  .lightbox img { max-width:96%; max-height:96%; border-radius:6px; }
</style>`;

if (!customElements.get("musicinfoplus-card")) {
  customElements.define("musicinfoplus-card", MusicInfoPlusCard);
}

window.customCards = window.customCards || [];
if (!window.customCards.some((c) => c.type === "musicinfoplus-card")) {
  window.customCards.push({
    type: "musicinfoplus-card",
    name: "MusicInfoPlus",
    description: "Genre, artist bio, photos and similar artists for whatever a media player is playing.",
    preview: false,
    documentationURL: "https://github.com/wayj84/musicinfoplus",
  });
}

// Handy for debugging from the browser console: musicinfoplus.clearCache()
window.musicinfoplus = { version: MIP_VERSION, clearCache: () => cache.clear(), lookup };
