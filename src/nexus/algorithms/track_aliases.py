"""Resolve aliases without sale or query information. Port of musicbrainz_shared_facts."""
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from itertools import combinations
import re
import unicodedata

ALBUM_YEAR = re.compile(r"\s*\((?:19|20)\d{2}\)\s*$")
PREFIX = re.compile(r"^\s*\d{1,3}\s*[-.:)]\s*(?=\w)")
DASH = re.compile(r"\s+[-–—]\s+")
ALBUM_TAIL = re.compile(r"^(.*?)\s*(?:\(([^()]*)\)|\s[-–—]\s([^–—]*))\s*$")
VERSION = re.compile(r"\b(remix|edit|mix|live|version|demo|acoustic|instrumental|remaster(?:ed)?)\b", re.I)
BARE_PREFIX = re.compile(r"\s*\d{1,3}\s*[-.:)]\s*")


def cleaned(artist, title, album, known_artists):
    title = PREFIX.sub("", title)
    fields = DASH.split(title, maxsplit=1)
    if not artist and len(fields) == 2 and normalize(fields[0]) in known_artists:
        artist, title = fields
    suffix = ALBUM_TAIL.fullmatch(title)
    if suffix and album:
        plain_title, parenthesis, dash = suffix.groups()
        tail = parenthesis or dash or ""
        if plain_title and normalize(tail) == normalize(album) and not VERSION.search(tail):
            title = plain_title
    return artist, title


def normalize(value):
    decomposed = unicodedata.normalize("NFKD", value.casefold())
    stripped = "".join(char for char in decomposed if not unicodedata.combining(char))
    return " ".join(re.findall(r"[^\W_]+", stripped))


@dataclass(frozen=True)
class Track:
    track_id: int
    title: str
    artist: str
    album: str


def compact(text):
    return normalize(text).replace(" ", "")


def artist_near(left, right):
    if left == right:
        return bool(left)
    shorter, longer = sorted((left, right), key=len)
    if (len(shorter) < 8 or " " not in shorter or " " not in longer
            or shorter.rsplit(" ", 1)[-1] != longer.rsplit(" ", 1)[-1]):
        return False
    gap = len(longer) - len(shorter)
    if gap == 0:
        return sum(a != b for a, b in zip(shorter, longer)) == 1
    if gap != 1:
        return False
    mismatch = next((i for i, (a, b) in enumerate(zip(shorter, longer)) if a != b), len(shorter))
    return shorter[mismatch:] == longer[mismatch + 1:]


def evidence_key(track):
    return normalize(track.artist), compact(track.title)


def album_key(album):
    return compact(ALBUM_YEAR.sub("", album))


def aliases(raw):
    known_artists = {normalize(artist) for _, _, artist, _ in raw if artist}
    adjusted = []
    for track_id, title, artist, album in raw:
        performer, name = cleaned(artist or "", title or "", album, known_artists)
        adjusted.append(Track(track_id, name, performer, album or ""))
    tracks, adjusted_names = resolve_names(adjusted)
    mapping, profile = group_tracks(tracks)
    return mapping, dict(profile, names_adjusted=adjusted_names)


def resolve_names(tracks):
    indexed = defaultdict(list)
    for track in tracks:
        indexed[compact(track.title)].append(track)
    stripped = []
    corroborated_suffixes = 0
    for track in tracks:
        suffix = ALBUM_TAIL.fullmatch(track.title)
        if suffix:
            base_title, parenthesis, dash = suffix.groups()
            tail = parenthesis or dash or ""
            artist = normalize(track.artist)
            if base_title and tail and not VERSION.search(tail) and any(
                candidate.album and album_key(tail) == album_key(candidate.album)
                and artist_near(artist, normalize(candidate.artist)) for candidate in indexed[compact(base_title)]
            ):
                stripped.append(replace(track, title=base_title))
                corroborated_suffixes += 1
                continue
        stripped.append(track)
    return stripped, corroborated_suffixes


def group_tracks(tracks):
    by_title = defaultdict(list)
    placeholders = []
    for row in tracks:
        key = compact(row.title)
        if not key or (not row.artist and (key.isdigit() or BARE_PREFIX.fullmatch(row.title))):
            placeholders.append({"track_id": row.track_id, "song_id": None, "title_key": None,
                                 "artist_keys": [], "song_title": None, "song_display": None})
        else:
            by_title[key].append(row)
    facts = list(placeholders)
    alias_merges = 0
    groups = 0
    for title_key, rows in by_title.items():
        names = defaultdict(set)
        for row in rows:
            name = normalize(row.artist)
            if name and row.album:
                names[name].add(album_key(row.album))
        representatives = {name: name for name in names}

        def representative(artist):
            while artist in representatives and representatives[artist] != artist:
                artist = representatives[artist]
            return artist

        for left, right in combinations(sorted(names), 2):
            if names[left] & names[right] and artist_near(left, right):
                lower, higher = sorted((representative(left), representative(right)))
                if lower != higher:
                    representatives[higher] = lower
                    alias_merges += 1
        families = defaultdict(list)
        for row in rows:
            artist = normalize(row.artist)
            tag = ("artist", representative(artist)) if artist else ("no-artist", album_key(row.album) or row.track_id)
            families[tag].append(row)
        for family in families.values():
            aliases = sorted({normalize(item.artist) for item in family if item.artist})
            display = Counter((item.title, item.artist) for item in family)
            title, performer = min(display, key=lambda item: (-display[item], -item[0].count(" "), item[0].casefold(), item))
            song_id = min(item.track_id for item in family)
            for row in family:
                facts.append({"track_id": row.track_id, "song_id": song_id, "title_key": title_key,
                              "artist_keys": aliases, "song_title": title,
                              "song_display": f"{title} by {performer}" if performer else title})
            groups += 1
    if len(facts) != len(tracks) or len({row["track_id"] for row in facts}) != len(tracks):
        raise ValueError("Entity resolution must retain each original track exactly once.")
    return facts, {"song_groups": groups, "tracks_without_resolved_title": len(placeholders), "artist_alias_merges": alias_merges}
