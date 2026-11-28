#!/usr/bin/env python3
import base64
import hashlib
import hmac
import json
import math
import re
import os
import secrets
import threading
import time
import unicodedata
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote, unquote, urlparse
from urllib.request import Request, urlopen

PORT = int(os.environ.get("VISION_PORT", "3100"))
DATA_DIR = Path(os.environ.get("VISION_DATA_DIR", "/data"))
ROSTER_FILE = DATA_DIR / "roster.json"
USERS_FILE = DATA_DIR / "users.json"
SEED_FILE = Path(os.environ.get("VISION_SEED_FILE", "/app/seed.json"))
USER_SEED_FILE = Path(os.environ.get("VISION_USER_SEED_FILE", "/app/users.seed.json"))
LOCK = threading.RLock()
SESSIONS = {}
LOGIN_FAILURES = {}

ROLES = {"Tank", "Heal", "MDPS", "RDPS"}
RANKS = {"Leitung", "Head offi", "Raidlead", "OFFI", "Schatzmeister", "Raider", "Member", "Probe", "Pause"}
DESTINATIONS = {"active", "pause"}
STATUSES = {"Sicher", "Unbekannt"}
FACTIONS = {"Allianz", "Horde", "Offen"}
CLASSES = {"Krieger", "Paladin", "Jäger", "Schurke", "Priester", "Schamane", "Magier", "Hexenmeister", "Druide", "Unbekannt"}
PROFESSIONS = {"Unbekannt", "Alchemie", "Schmiedekunst", "Verzauberkunst", "Ingenieurskunst", "Kräuterkunde", "Lederverarbeitung", "Bergbau", "Kürschnerei", "Schneiderei", "Inschriftenkunde", "Juwelierskunst"}
RACES = {"Unbekannt", "Mensch", "Zwerg", "Nachtelf", "Gnom", "Orc", "Tauren", "Troll", "Verlassener", "Himmelsgeborene"}

def ensure_data_dir():
    DATA_DIR.mkdir(parents=True, exist_ok=True)

def initialize_files():
    ensure_data_dir()
    if not ROSTER_FILE.exists() and SEED_FILE.exists():
        seed = read_json(SEED_FILE, {"active": [], "paused": []})
        players = []
        for i, item in enumerate(seed.get("active", []), 1):
            character, real, role, rank, status, st, ag = item
            players.append({
                "id": f"forever-a-{i}", "character": character, "real": real, "race": "Unbekannt",
                "faction": "Offen", "className": "Unbekannt", "spec": "", "offSpec": "", "role": role,
                "status": status, "prof1": "Unbekannt", "prof2": "Unbekannt", "guildPosition": rank,
                "ST": st, "AG": ag, "destination": "active",
                "section": "Tanks" if role == "Tank" else "Heals" if role == "Heal" else "DPS"
            })
        for i, item in enumerate(seed.get("paused", []), 1):
            character, real, role, rank = item
            players.append({
                "id": f"forever-p-{i}", "character": character, "real": real, "race": "Unbekannt",
                "faction": "Offen", "className": "Unbekannt", "spec": "", "offSpec": "", "role": role,
                "status": "Unbekannt", "prof1": "Unbekannt", "prof2": "Unbekannt", "guildPosition": rank,
                "ST": "", "AG": "", "destination": "pause", "section": "Pause"
            })
        atomic_write(ROSTER_FILE, {"version": 1, "players": players})
    if not USERS_FILE.exists() and USER_SEED_FILE.exists():
        users = read_json(USER_SEED_FILE, {"version": 1, "users": []})
        atomic_write(USERS_FILE, users)
        try:
            os.chmod(USERS_FILE, 0o600)
        except OSError:
            pass

def atomic_write(path, data):
    ensure_data_dir()
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)

def read_json(path, fallback):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return fallback
    except Exception:
        return fallback

def folded(value):
    text = unicodedata.normalize("NFD", str(value or ""))
    return "".join(ch for ch in text if unicodedata.category(ch) != "Mn").casefold()

def b64u_decode(text):
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))

def hash_password(password, salt_b64, iterations):
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), b64u_decode(salt_b64), int(iterations))

def verify_password(password, record):
    try:
        expected = b64u_decode(record["hash"])
        actual = hash_password(password, record["salt"], record["iterations"])
        return hmac.compare_digest(actual, expected)
    except Exception:
        return False

def make_password_record(password):
    salt = secrets.token_bytes(16)
    iterations = 300_000
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return {
        "salt": base64.urlsafe_b64encode(salt).decode().rstrip("="),
        "hash": base64.urlsafe_b64encode(digest).decode().rstrip("="),
        "iterations": iterations,
    }

def clean_string(value, max_len=100):
    if not isinstance(value, str):
        return ""
    return value.strip()[:max_len]

def normalize_player(data):
    keys = ["character","real","race","faction","className","spec","offSpec","role","status","prof1","prof2","guildPosition","ST","AG","destination","rerolls"]
    p = {key: clean_string(data.get(key, "")) for key in keys}
    if not p["character"]:
        raise ValueError("Charaktername ist erforderlich.")
    if p["role"] not in ROLES:
        raise ValueError("Ungültige Rolle.")
    if p["destination"] not in DESTINATIONS:
        raise ValueError("Ungültiger Kaderbereich.")
    if p["guildPosition"] not in RANKS:
        raise ValueError("Ungültiger Gildenrang.")
    if p.get("rerolls", "") not in {"", "0", "1", "2"}:
        p["rerolls"] = ""
    if p["guildPosition"] == "Pause":
        p["destination"] = "pause"
    if p["status"] not in STATUSES:
        raise ValueError("Ungültiger Status.")
    p["race"] = p["race"] or "Unbekannt"
    if p["race"] not in RACES:
        raise ValueError("Ungültiges Volk.")
    p["faction"] = p["faction"] if p["faction"] in FACTIONS else "Offen"
    p["className"] = p["className"] or "Unbekannt"
    if p["className"] not in CLASSES:
        raise ValueError("Ungültige Klasse.")
    p["prof1"] = p["prof1"] or "Unbekannt"
    p["prof2"] = p["prof2"] or "Unbekannt"
    if p["prof1"] not in PROFESSIONS or p["prof2"] not in PROFESSIONS:
        raise ValueError("Ungültiger Beruf.")
    if p["prof1"] != "Unbekannt" and p["prof1"] == p["prof2"]:
        raise ValueError("Bitte zwei unterschiedliche Berufe auswählen.")
    p["section"] = "Pause" if p["destination"] == "pause" else "Tanks" if p["role"] == "Tank" else "Heals" if p["role"] == "Heal" else "DPS"
    return p

def load_roster():
    with LOCK:
        data = read_json(ROSTER_FILE, {"version": 1, "players": []})
        players = data.get("players")
        return players if isinstance(players, list) else []

def save_roster(players):
    with LOCK:
        atomic_write(ROSTER_FILE, {"version": 1, "updatedAt": int(time.time()), "players": players})

def load_users():
    with LOCK:
        data = read_json(USERS_FILE, {"version": 1, "users": []})
        users = data.get("users")
        return users if isinstance(users, list) else []

def save_users(users):
    with LOCK:
        atomic_write(USERS_FILE, {"version": 1, "updatedAt": int(time.time()), "users": users})
        try:
            os.chmod(USERS_FILE, 0o600)
        except OSError:
            pass

def public_user(user):
    return {"id": user["id"], "username": user["username"], "role": user["role"]}

def prune_sessions():
    now = time.time()
    for token, item in list(SESSIONS.items()):
        if item.get("expires", 0) <= now:
            SESSIONS.pop(token, None)


# Public level lookups are isolated from roster/auth persistence. All state below
# is in memory, and no URL supplied by a player is ever requested.
LEVEL_REFRESH_SECONDS = 900
LEVEL_MAX_AGE_SECONDS = 24 * 3600
LEVEL_COMPARE_BUDGET_SECONDS = 90
LEVEL_COMPARE_BATCH_LIMIT = 60
LEVEL_COMPARE_RESUME_SECONDS = 60
LEVEL_COMPARE_PAUSE_SECONDS = 0.6
LEVEL_HTTP_TIMEOUT_SECONDS = 10
LEVEL_RESPONSE_LIMIT = 2 * 1024 * 1024
PROFESSION_REFRESH_SECONDS = 3600
PROFESSION_BATCH_BUDGET_SECONDS = 45
PROFESSION_BATCH_LIMIT = 24
PROFESSION_BATCH_PAUSE_SECONDS = 0.4
BLIZZARD_LEVEL_ENDPOINT = "https://worldofwarcraft.blizzard.com/de-de/graphql"
BLIZZARD_GUILD_URL = "https://worldofwarcraft.blizzard.com/de-de/forever/eu/armory/guild/vision"
BLIZZARD_CHARACTER_BASE = "https://worldofwarcraft.blizzard.com/de-de/forever/eu/armory/character/"
WOWHEAD_LEVEL_ENDPOINT = "https://www.wowhead.com/forever/saved-characters/lookup"
# Forever's nine primary profession skill-line IDs. Secondary skills are separate.
FOREVER_PRIMARY_PROFESSIONS = {
    "164": "Schmiedekunst",
    "165": "Lederverarbeitung",
    "171": "Alchemie",
    "182": "Kräuterkunde",
    "186": "Bergbau",
    "197": "Schneiderei",
    "202": "Ingenieurskunst",
    "333": "Verzauberkunst",
    "393": "Kürschnerei",
}
BLIZZARD_LEVEL_HEADERS = {
    "Accept": "application/graphql-response+json,application/json;q=0.9",
    "Content-Type": "application/json",
    "X-Static": "false",
    # The website uses its Referer to select Forever instead of Retail.
    "Referer": BLIZZARD_GUILD_URL,
}
BLIZZARD_LEVEL_PAYLOAD = {
    "operationName": "GetGuildRoster",
    "variables": {
        "guild": {"nameSlug": "vision", "region": "eu"},
        "showMessageOfTheDay": False,
        "showRoles": False,
    },
    "extensions": {
        "clientLibrary": {"name": "@apollo/client", "version": "4.1.7"},
        "persistedQuery": {
            "version": 1,
            "sha256Hash": "5f32b85faa248d321a08645d470fb38b82be64b9abd8b5b5fd2816620546794b",
        },
    },
}


class LevelSourceError(Exception):
    def __init__(self, reason, retry_after=None, stop_batch=False):
        super().__init__(reason)
        self.reason = str(reason)
        self.retry_after = (
            float(retry_after)
            if isinstance(retry_after, (int, float))
            and not isinstance(retry_after, bool)
            and math.isfinite(retry_after)
            and retry_after >= 0
            else None
        )
        self.stop_batch = bool(stop_batch)


def _level_iso(value):
    if value is None or isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(value):
        return None
    try:
        return datetime.fromtimestamp(value, timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    except (ValueError, OverflowError, OSError):
        return None


def _level_name_text(value):
    return " ".join(unicodedata.normalize("NFC", value).split()) if isinstance(value, str) else ""


def level_name_key(value):
    # Match the frontend exactly: keep notes here so a rename hides an old value.
    return _level_name_text(value).lower()


def _level_match_key(value):
    # Trailing display annotations are excluded only from identity matching.
    return level_name_key(re.sub(r"(?:\s*\([^()]*\))+\s*$", "", _level_name_text(value)))


def _level_valid_number(value, maximum=1000):
    return isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= min(maximum, 1000)


def _level_retry_after(value, now=None):
    if not value:
        return None
    try:
        seconds = float(value)
        return max(0.0, seconds) if math.isfinite(seconds) else None
    except (ValueError, TypeError):
        try:
            when = parsedate_to_datetime(str(value))
            if when.tzinfo is None:
                when = when.replace(tzinfo=timezone.utc)
            return max(0.0, when.timestamp() - (time.time() if now is None else now))
        except (ValueError, TypeError, OverflowError):
            return None


def _level_post_json(url, payload, headers):
    # Only the two constant endpoints above call this helper.
    request = Request(
        url,
        data=json.dumps(payload, separators=(",", ":")).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with urlopen(request, timeout=LEVEL_HTTP_TIMEOUT_SECONDS) as response:
            body = response.read(LEVEL_RESPONSE_LIMIT + 1)
    except HTTPError as exc:
        raise LevelSourceError(
            "http_" + str(exc.code),
            retry_after=_level_retry_after(exc.headers.get("Retry-After") if exc.headers else None),
            stop_batch=True,
        ) from exc
    except (URLError, TimeoutError, OSError) as exc:
        raise LevelSourceError("connection_failed", stop_batch=True) from exc
    if len(body) > LEVEL_RESPONSE_LIMIT:
        raise LevelSourceError("response_too_large", stop_batch=True)
    try:
        parsed = json.loads(body.decode("utf-8"))
    except (ValueError, UnicodeError) as exc:
        raise LevelSourceError("invalid_json", stop_batch=True) from exc
    if not isinstance(parsed, dict):
        raise LevelSourceError("invalid_response", stop_batch=True)
    return parsed


def fetch_blizzard_levels():
    return _level_post_json(BLIZZARD_LEVEL_ENDPOINT, BLIZZARD_LEVEL_PAYLOAD, BLIZZARD_LEVEL_HEADERS)


def fetch_wowhead_lookup(member):
    return _level_post_json(
        WOWHEAD_LEVEL_ENDPOINT,
        {"region": "eu", "firstName": member["name"], "surname": member["surname"]},
        {
            "User-Agent": "VisionGuildRoster/1.0 (+https://vision-eu.de)",
            "Origin": "https://vision-eu.de",
            "Content-Type": "application/json",
        },
    )


def parse_blizzard_guild(payload):
    if not isinstance(payload, dict) or payload.get("errors"):
        raise LevelSourceError("blizzard_graphql_error")
    data = payload.get("data")
    guild = data.get("Guild") if isinstance(data, dict) else None
    roster = guild.get("roster") if isinstance(guild, dict) else None
    if not isinstance(roster, list) or not roster:
        raise LevelSourceError("missing_or_empty_guild")
    constants = data.get("GameConstants")
    if constants is not None and not isinstance(constants, dict):
        raise LevelSourceError("invalid_game_constants")
    maximum = (constants or {}).get("maxLevel")
    if maximum is not None and not _level_valid_number(maximum):
        raise LevelSourceError("invalid_max_level")
    result = []
    for row in roster:
        member = row.get("character") if isinstance(row, dict) else None
        if not isinstance(member, dict):
            raise LevelSourceError("invalid_guild_member")
        name, surname = _level_name_text(member.get("name")), _level_name_text(member.get("surname"))
        level = member.get("level")
        if (
            not name or not surname
            or not _level_valid_number(level, maximum or 1000)
            or not isinstance(member.get("isOutdated"), bool)
            or (member.get("region") is not None and member.get("region") != "eu")
        ):
            raise LevelSourceError("invalid_guild_member")
        result.append({
            "name": name,
            "surname": surname,
            "level": level,
            "isOutdated": member["isOutdated"],
            "_id": member.get("_id") if isinstance(member.get("_id"), str) else None,
            "class": dict(member["class"]) if isinstance(member.get("class"), dict) else None,
        })
    # Duplicate full names are retained and marked ambiguous by the resolver.
    return result


def _level_unavailable(reason, checked_at=None):
    result = {
        "status": "unavailable", "level": None, "checkedAt": _level_iso(checked_at),
        "sourceUpdatedAt": None,
    }
    if reason:
        result["reason"] = reason
    return result


def _wowhead_professions(character):
    skills = character.get("skills")
    if not isinstance(skills, dict):
        return None
    maxima = character.get("skillMax")
    if not isinstance(maxima, dict):
        maxima = {}
    professions = []
    for skill_id, name in FOREVER_PRIMARY_PROFESSIONS.items():
        skill = skills.get(skill_id, 0)
        if type(skill) is int and skill == 0:
            continue
        if not _level_valid_number(skill):
            return None
        maximum = maxima.get(skill_id)
        professions.append({
            "name": name,
            "skill": skill,
            "maxSkill": maximum if _level_valid_number(maximum) and maximum >= skill else None,
        })
    return professions if 1 <= len(professions) <= 2 else None


def parse_wowhead_result(payload, member, checked_at):
    if not isinstance(payload, dict):
        raise LevelSourceError("invalid_response", stop_batch=True)
    status = payload.get("status")
    if status == "throttled":
        raise LevelSourceError("throttled", stop_batch=True)
    if status in ("notFound", "invalid", "unavailable"):
        return _level_unavailable("not_found" if status == "notFound" else status, checked_at)
    if status != "found":
        raise LevelSourceError("invalid_response", stop_batch=True)
    character = payload.get("character")
    armory = character.get("armory") if isinstance(character, dict) else None
    if not isinstance(character, dict) or not isinstance(armory, dict):
        return _level_unavailable("invalid_response", checked_at)
    if (
        level_name_key(character.get("name")) != level_name_key(member.get("name"))
        or level_name_key(armory.get("surname")) != level_name_key(member.get("surname"))
        or armory.get("region") != "eu"
        or character.get("realm") != "@eu"
        or not isinstance(character.get("dataEnv"), int)
        or isinstance(character.get("dataEnv"), bool)
        or character.get("dataEnv") != 16
    ):
        return _level_unavailable("identity_mismatch", checked_at)
    expected_id = member.get("armoryId")
    if expected_id is not None and armory.get("id") != expected_id:
        return _level_unavailable("identity_mismatch", checked_at)
    level = character.get("level")
    if not _level_valid_number(level):
        return _level_unavailable("invalid_level", checked_at)
    source_updated = None
    for value in (armory.get("lastModified"), character.get("timestamp")):
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
            source_updated = _level_iso(value)
            if source_updated is not None:
                break
    result = {
        "status": "match" if level == member["level"] else "different",
        "level": level,
        "checkedAt": _level_iso(checked_at),
        "sourceUpdatedAt": source_updated,
    }
    professions = _wowhead_professions(character)
    if professions is not None:
        result["professions"] = professions
    return result


class _BlizzardProfessionStateParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []
        self.capturing = False
        self.matches = 0

    def handle_starttag(self, tag, attrs):
        if tag == "script" and dict(attrs).get("id") == "character-profile-mount-initial-state":
            self.matches += 1
            self.capturing = True

    def handle_data(self, data):
        if self.capturing:
            self.parts.append(data)

    def handle_endtag(self, tag):
        if tag == "script":
            self.capturing = False


def _blizzard_profession_slug(member):
    name, surname = (level_name_key(member.get(key)) for key in ("name", "surname"))
    if not name or not surname:
        return None
    member_id = member.get("_id")
    if isinstance(member_id, str) and member_id.startswith("eu-"):
        slug = member_id[3:]
    else:
        slug = re.sub(r"\s+", "-", f"{name} {surname}")
    return slug if slug and all(char.isalnum() or char in "-'" for char in slug) else None


def parse_blizzard_profession_profile(html, member):
    slug = _blizzard_profession_slug(member)
    if slug is None or not isinstance(html, str):
        return None
    parser = _BlizzardProfessionStateParser()
    parser.feed(html)
    parser.close()
    if parser.matches != 1:
        return None
    variable, _, raw = "".join(parser.parts).partition("=")
    if variable.strip() != "var characterProfileInitialState":
        return None
    try:
        state = json.loads(raw.strip().removesuffix(";"))
    except (ValueError, RecursionError):
        return None
    character = state.get("character") if isinstance(state, dict) else None
    if not isinstance(character, dict):
        return None
    guild = character.get("guild")
    if (
        level_name_key(character.get("name")) != level_name_key(member.get("name"))
        or level_name_key(character.get("surname")) != level_name_key(member.get("surname"))
        or character.get("region") != "eu"
        or character.get("slug") != slug
        or character.get("isOutdated") is not False
        or not isinstance(guild, dict)
        or guild.get("region") != "eu"
        or guild.get("slug") != "vision"
    ):
        return None

    professions = character.get("professions")
    primaries = professions.get("primaries") if isinstance(professions, dict) else None
    if not isinstance(primaries, list) or not 1 <= len(primaries) <= 2:
        return None
    confirmed = []
    seen = set()
    for primary in primaries:
        if not isinstance(primary, dict):
            return None
        name = FOREVER_PRIMARY_PROFESSIONS.get(str(primary.get("id")))
        if name is None:
            continue
        tiers = primary.get("tiers")
        if name in seen or not isinstance(tiers, list) or not tiers:
            return None
        seen.add(name)
        ranks = []
        for tier in tiers:
            if not isinstance(tier, dict):
                return None
            skill = tier.get("skillPoints")
            if type(skill) is int and skill == 0:
                continue
            if not _level_valid_number(skill):
                return None
            maximum = tier.get("maxSkillPoints")
            ranks.append({
                "name": name,
                "skill": skill,
                "maxSkill": maximum if _level_valid_number(maximum) and maximum >= skill else None,
            })
        if len(ranks) > 1:
            return None
        confirmed.extend(ranks)
    if not confirmed:
        return None
    updated = character.get("lastUpdatedTimestamp")
    epoch = updated.get("epoch") if isinstance(updated, dict) else None
    source_updated = _level_iso(epoch / 1000) if type(epoch) is int and 0 < epoch <= 253402300799999 else None
    return {"source": "blizzard-armory", "sourceUpdatedAt": source_updated, "professions": confirmed}


def fetch_blizzard_profession_profile(member):
    slug = _blizzard_profession_slug(member)
    if slug is None:
        return None
    request = Request(
        BLIZZARD_CHARACTER_BASE + quote(slug, safe="-"),
        headers={"Accept": "text/html", "User-Agent": "VisionGuildRoster/1.0 (+https://vision-eu.de)"},
    )
    try:
        with urlopen(request, timeout=LEVEL_HTTP_TIMEOUT_SECONDS) as response:
            if not response.geturl().startswith(BLIZZARD_CHARACTER_BASE):
                return None
            body = response.read(LEVEL_RESPONSE_LIMIT + 1)
    except HTTPError as exc:
        if exc.code in (404, 410):
            return None
        raise LevelSourceError(
            "armory_professions_http_" + str(exc.code),
            retry_after=_level_retry_after(exc.headers.get("Retry-After") if exc.headers else None),
            stop_batch=True,
        ) from exc
    except (URLError, TimeoutError, OSError) as exc:
        raise LevelSourceError("armory_professions_connection_failed", stop_batch=True) from exc
    if len(body) > LEVEL_RESPONSE_LIMIT:
        raise LevelSourceError("armory_professions_response_too_large", stop_batch=True)
    try:
        html = body.decode("utf-8")
    except UnicodeError as exc:
        raise LevelSourceError("armory_professions_invalid_html", stop_batch=True) from exc
    return parse_blizzard_profession_profile(html, member)


class LevelsService:
    """Refresh the guild and run bounded character lookups in one background worker."""

    def __init__(
        self, roster_loader=load_roster, guild_fetch=None, wowhead_fetch=None,
        clock=None, sleeper=None, monotonic=None, start_thread=None, profession_fetch=None,
    ):
        self._roster_loader = roster_loader
        self._guild_fetch = guild_fetch or fetch_blizzard_levels
        self._wowhead_fetch = wowhead_fetch or fetch_wowhead_lookup
        self._profession_fetch = profession_fetch
        self._clock = clock or time.time
        self._sleeper = sleeper or time.sleep
        self._monotonic = monotonic or time.monotonic
        self._start_thread = start_thread or self._launch
        self._lock = threading.RLock()
        self._running = False
        self._guild_refreshing = False
        self._guild_checked = None
        self._guild_next = 0.0
        self._guild_error = None
        self._guild_failures = 0
        self._members = {}
        self._first_names = {}
        self._trusted = {}
        self._comparisons = {}
        self._compare_next = 0.0
        self._compare_failures = 0
        self._profession_profiles = {}
        self._profession_next = 0.0
        self._profession_failures = 0

    @staticmethod
    def _launch(target):
        threading.Thread(target=target, name="vision-level-sync", daemon=True).start()

    @staticmethod
    def _backoff(failures, retry_after=None):
        delay = min(3600, 60 * (2 ** min(max(failures - 1, 0), 6)))
        return max(delay, retry_after or 0)

    def _players(self):
        players = self._roster_loader()
        return players if isinstance(players, list) else []

    def _targets(self, players):
        targets = {}
        for player in players:
            if not isinstance(player, dict):
                continue
            key = _level_match_key(player.get("character"))
            if " " not in key:
                continue
            matches = self._members.get(key, [])
            if len(matches) == 1 and not matches[0]["isOutdated"]:
                targets[key] = matches[0]
        return targets

    def _pending_comparisons(self, players):
        targets = self._targets(players)
        due = []
        for key, member in targets.items():
            cached = self._comparisons.get(key)
            if (
                cached is None or cached.get("_retry")
                or cached.get("_checked", -1) < (self._guild_checked or 0)
            ):
                due.append((key, member))
        due.sort(key=lambda item: self._comparisons.get(item[0], {}).get("_checked", float("-inf")))
        return due

    def _pending_professions(self, players, now):
        active_first = sorted(
            (p for p in players if isinstance(p, dict)),
            key=lambda p: p.get("destination") != "active",
        )
        due = []
        for key, member in self._targets(active_first).items():
            if not member["_id"] or len(self._comparisons.get(key, {}).get("professions", ())) >= 2:
                continue
            cached = self._profession_profiles.get((key, member["_id"]))
            if cached is None or now - cached[0] >= PROFESSION_REFRESH_SECONDS:
                due.append((key, member))
        return due

    def snapshot(self):
        # Read current names each time. A changed name never inherits another value.
        players = self._players()
        now = self._clock()
        launch = None
        with self._lock:
            guild_due = now >= self._guild_next
            comparisons_due = (
                self._guild_checked is not None and self._guild_error is None
                and now >= self._compare_next
                and bool(self._pending_comparisons(players))
            )
            professions_due = (
                self._profession_fetch is not None and not self._running
                and self._guild_checked is not None and self._guild_error is None
                and now >= self._profession_next
                and bool(self._pending_professions(players, now))
            )
            if not self._running and (guild_due or comparisons_due or professions_due):
                self._running = True
                self._guild_refreshing = guild_due
                launch = lambda: self._worker(guild_due)
            status = (
                "refreshing" if self._guild_refreshing else
                "error" if self._guild_error else
                "ok" if self._guild_checked is not None else "refreshing"
            )
            response = {
                "status": status,
                "checkedAt": _level_iso(self._guild_checked),
                "nextUpdateAt": _level_iso(self._guild_next) if self._guild_next > 0 else None,
                "refreshSeconds": LEVEL_REFRESH_SECONDS,
                "source": "blizzard-armory",
                "levels": {},
            }
            for player in players:
                if isinstance(player, dict) and player.get("id") is not None:
                    response["levels"][str(player["id"])] = self._entry(player, now)
        if launch is not None:
            try:
                self._start_thread(launch)
            except Exception:
                self._guild_failed(LevelSourceError("worker_start_failed"))
                with self._lock:
                    self._running = False
                    self._guild_refreshing = False
        return response

    def _entry(self, player, now):
        name_key = level_name_key(player.get("character"))
        key = _level_match_key(player.get("character"))
        entry = {
            "nameKey": name_key, "level": None, "status": "pending",
            "character": None, "checkedAt": None, "armoryUrl": None,
            "comparison": _level_unavailable("pending"),
        }
        if " " not in key:
            ambiguous = len(self._first_names.get(key, [])) > 1
            entry["status"] = "ambiguous" if ambiguous else "missing_name"
            entry["comparison"] = _level_unavailable(entry["status"])
            return entry
        if self._guild_checked is None:
            return entry
        matches = self._members.get(key, [])
        if len(matches) != 1:
            entry["status"] = "ambiguous" if matches else "not_found"
            entry["checkedAt"] = _level_iso(self._guild_checked)
            entry["comparison"] = _level_unavailable(entry["status"])
            return entry
        member = matches[0]
        full_name = member["name"] + " " + member["surname"]
        entry["character"] = full_name
        entry["armoryUrl"] = BLIZZARD_CHARACTER_BASE + quote(
            re.sub(r"\s+", "-", level_name_key(full_name)), safe="-"
        )
        trusted = self._trusted.get(key)
        if trusted is not None:
            entry["checkedAt"] = _level_iso(trusted["checked"])
            if now - trusted["checked"] <= LEVEL_MAX_AGE_SECONDS:
                entry["level"] = trusted["level"]
        stale = (
            trusted is None or entry["level"] is None or member["isOutdated"]
            or self._guild_error is not None
            or now - self._guild_checked >= LEVEL_REFRESH_SECONDS
        )
        entry["status"] = "stale" if stale else "ok"
        cached = self._comparisons.get(key)
        if cached:
            comparison = {k: v for k, v in cached.items() if not k.startswith("_")}
            if comparison.get("level") is not None and entry["level"] is not None:
                comparison["status"] = (
                    "match" if comparison["level"] == entry["level"] else "different"
                )
            elif entry["level"] is None:
                comparison = _level_unavailable("blizzard_unavailable")
            entry["comparison"] = comparison
        profile = self._profession_profiles.get((key, member["_id"]))
        if profile and profile[1] is not None and now - profile[0] <= LEVEL_MAX_AGE_SECONDS and not member["isOutdated"]:
            entry["professionProfile"] = profile[1]
        return entry

    def _guild_failed(self, error):
        now = self._clock()
        with self._lock:
            self._guild_failures += 1
            self._guild_error = error.reason
            self._guild_next = now + self._backoff(self._guild_failures, error.retry_after)
            self._guild_refreshing = False

    def _publish_guild(self, members):
        now = self._clock()
        index, first_names = {}, {}
        for member in members:
            key = level_name_key(member["name"] + " " + member["surname"])
            index.setdefault(key, []).append(member)
            first_names.setdefault(level_name_key(member["name"]), []).append(member)
        with self._lock:
            self._members = index
            self._first_names = first_names
            self._guild_checked = now
            self._guild_next = now + LEVEL_REFRESH_SECONDS
            self._guild_error = None
            self._guild_failures = 0
            self._guild_refreshing = False
            self._trusted = {key: value for key, value in self._trusted.items() if key in index}
            self._comparisons = {key: value for key, value in self._comparisons.items() if key in index}
            self._profession_profiles = {
                identity: value for identity, value in self._profession_profiles.items()
                if len(index.get(identity[0], ())) == 1 and index[identity[0]][0]["_id"] == identity[1]
            }
            for key, matches in index.items():
                if len(matches) == 1 and not matches[0]["isOutdated"]:
                    self._trusted[key] = {"level": matches[0]["level"], "checked": now}
            # Comparison backoff survives a successful guild update.

    def _worker(self, refresh_guild):
        started = self._monotonic()
        try:
            if refresh_guild:
                try:
                    members = parse_blizzard_guild(self._guild_fetch())
                except LevelSourceError as exc:
                    self._guild_failed(exc)
                    return
                except Exception:
                    self._guild_failed(LevelSourceError("blizzard_unavailable"))
                    return
                # Release the lock and make levels available before any comparison.
                self._publish_guild(members)
            self._compare_batch(started)
            if self._profession_fetch is not None:
                self._profession_batch()
        finally:
            with self._lock:
                self._running = False
                self._guild_refreshing = False

    def _compare_batch(self, started):
        players = self._players()
        with self._lock:
            if self._guild_error or self._clock() < self._compare_next:
                return
            candidates = self._pending_comparisons(players)
        attempts = 0
        stopped = False
        for key, member in candidates:
            elapsed = self._monotonic() - started
            if (
                attempts >= LEVEL_COMPARE_BATCH_LIMIT
                or elapsed + LEVEL_HTTP_TIMEOUT_SECONDS >= LEVEL_COMPARE_BUDGET_SECONDS
            ):
                break
            attempts += 1
            retry = False
            error = None
            try:
                payload = self._wowhead_fetch(member)
                checked = self._clock()
                comparison = parse_wowhead_result(payload, member, checked)
            except LevelSourceError as exc:
                error = exc
                checked = self._clock()
                comparison = _level_unavailable(exc.reason, checked)
                retry = True
            except Exception:
                error = LevelSourceError("wowhead_unavailable", stop_batch=True)
                checked = self._clock()
                comparison = _level_unavailable(error.reason, checked)
                retry = True
            with self._lock:
                self._comparisons[key] = dict(comparison, _checked=checked, _retry=retry)
                if error is not None:
                    self._compare_failures += 1
                    self._compare_next = checked + self._backoff(
                        self._compare_failures, error.retry_after
                    )
                    stopped = True
                else:
                    self._compare_failures = 0
            if stopped:
                break
            if attempts < len(candidates):
                self._sleeper(LEVEL_COMPARE_PAUSE_SECONDS)
        with self._lock:
            if not stopped:
                remaining = bool(self._pending_comparisons(players))
                self._compare_next = (
                    self._clock() + LEVEL_COMPARE_RESUME_SECONDS if remaining else 0.0
                )

    def _profession_batch(self):
        players = self._players()
        started = self._monotonic()
        with self._lock:
            now = self._clock()
            if self._guild_error or now < self._profession_next:
                return
            pending = self._pending_professions(players, now)
        for key, member in pending[:PROFESSION_BATCH_LIMIT]:
            if self._monotonic() - started + LEVEL_HTTP_TIMEOUT_SECONDS >= PROFESSION_BATCH_BUDGET_SECONDS:
                break
            try:
                profile = self._profession_fetch(member)
            except Exception as exc:
                retry_after = exc.retry_after if isinstance(exc, LevelSourceError) else None
                with self._lock:
                    self._profession_failures += 1
                    self._profession_next = self._clock() + self._backoff(self._profession_failures, retry_after)
                return
            with self._lock:
                self._profession_profiles[(key, member["_id"])] = (self._clock(), profile)
                self._profession_failures = 0
            self._sleeper(PROFESSION_BATCH_PAUSE_SECONDS)
        with self._lock:
            if pending:
                self._profession_next = self._clock() + LEVEL_COMPARE_RESUME_SECONDS


LEVELS = LevelsService(profession_fetch=fetch_blizzard_profession_profile)


class Handler(BaseHTTPRequestHandler):
    server_version = "VisionForever/1.0"

    def log_message(self, fmt, *args):
        print("%s - %s" % (self.address_string(), fmt % args), flush=True)

    def request_path(self):
        return urlparse(self.path).path

    def send_json(self, status, data, headers=None):
        body = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "same-origin")
        if headers:
            for key, value in headers.items():
                self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def read_body(self):
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            raise ValueError("Ungültige Anfrage.")
        if length > 1_000_000:
            raise ValueError("Anfrage zu groß.")
        raw = self.rfile.read(length) if length else b"{}"
        try:
            return json.loads(raw.decode("utf-8"))
        except Exception:
            raise ValueError("Ungültiges JSON.")

    def cookies(self):
        jar = cookies.SimpleCookie()
        try:
            jar.load(self.headers.get("Cookie", ""))
        except cookies.CookieError:
            pass
        return jar

    def current_user(self):
        prune_sessions()
        morsel = self.cookies().get("vision_session")
        if not morsel:
            return None
        session = SESSIONS.get(morsel.value)
        if not session or session["expires"] <= time.time():
            return None
        users = load_users()
        return next((u for u in users if u.get("id") == session.get("user_id")), None)

    def require_user(self, admin=False):
        user = self.current_user()
        if not user:
            self.send_json(401, {"error": "Bitte zuerst anmelden."})
            return None
        if admin and user.get("role") != "admin":
            self.send_json(403, {"error": "Nur der Haupt-Admin darf das."})
            return None
        return user

    def do_GET(self):
        path = self.request_path()
        if path == "/api/health":
            return self.send_json(200, {"ok": True, "service": "vision-api"})
        if path == "/api/roster":
            return self.send_json(200, {"players": load_roster(), "source": "live"})
        if path == "/api/levels":
            return self.send_json(200, LEVELS.snapshot())
        if path == "/api/session":
            user = self.current_user()
            return self.send_json(200, {"user": public_user(user) if user else None})
        if path == "/api/users":
            if not self.require_user(admin=True):
                return
            return self.send_json(200, {"users": [public_user(u) for u in load_users()]})
        return self.send_json(404, {"error": "Nicht gefunden."})

    def do_POST(self):
        path = self.request_path()
        try:
            body = self.read_body()
        except ValueError as exc:
            return self.send_json(400, {"error": str(exc)})

        if path == "/api/login":
            ip = self.client_address[0]
            now = time.time()
            failures = [t for t in LOGIN_FAILURES.get(ip, []) if now - t < 600]
            LOGIN_FAILURES[ip] = failures
            if len(failures) >= 8:
                return self.send_json(429, {"error": "Zu viele Anmeldeversuche. Bitte später erneut versuchen."})
            username = clean_string(body.get("username", ""), 80)
            password = str(body.get("password", ""))
            users = load_users()
            user = next((u for u in users if folded(u.get("username")) == folded(username)), None)
            if not user or not verify_password(password, user.get("password", {})):
                failures.append(now)
                LOGIN_FAILURES[ip] = failures
                return self.send_json(401, {"error": "Benutzername oder Kennwort ist falsch."})
            LOGIN_FAILURES.pop(ip, None)
            token = secrets.token_urlsafe(32)
            SESSIONS[token] = {"user_id": user["id"], "expires": now + 8 * 3600}
            cookie = f"vision_session={token}; Path=/; Max-Age={8*3600}; HttpOnly; Secure; SameSite=Strict"
            return self.send_json(200, {"user": public_user(user)}, {"Set-Cookie": cookie})

        if path == "/api/logout":
            morsel = self.cookies().get("vision_session")
            if morsel:
                SESSIONS.pop(morsel.value, None)
            return self.send_json(200, {"ok": True}, {"Set-Cookie": "vision_session=; Path=/; Max-Age=0; HttpOnly; Secure; SameSite=Strict"})

        if path == "/api/player":
            if not self.require_user():
                return
            try:
                player = normalize_player(body.get("player") or {})
                players = load_roster()
                if any(folded(p.get("character")) == folded(player["character"]) for p in players):
                    raise ValueError("Dieser Charakter ist bereits im Kader.")
                player["id"] = "forever-" + secrets.token_hex(8)
                players.append(player)
                save_roster(players)
                return self.send_json(201, {"players": players, "source": "live"})
            except ValueError as exc:
                return self.send_json(400, {"error": str(exc)})

        if path == "/api/password":
            user = self.require_user()
            if not user:
                return
            current = str(body.get("currentPassword", ""))
            new = str(body.get("newPassword", ""))
            users = load_users()
            entry = next((u for u in users if u.get("id") == user.get("id")), None)
            if not entry or not verify_password(current, entry.get("password", {})):
                return self.send_json(400, {"error": "Das aktuelle Kennwort ist falsch."})
            entry["password"] = make_password_record(new)
            save_users(users)
            SESSIONS.clear()
            return self.send_json(200, {"ok": True})

        if path == "/api/users":
            if not self.require_user(admin=True):
                return
            username = clean_string(body.get("username", ""), 80)
            password = str(body.get("password", ""))
            if len(username) < 2:
                return self.send_json(400, {"error": "Benutzername ist zu kurz."})
            users = load_users()
            if any(folded(u.get("username")) == folded(username) for u in users):
                return self.send_json(409, {"error": "Dieser Benutzername existiert bereits."})
            users.append({"id": "user-" + secrets.token_hex(6), "username": username, "role": "moderator", "password": make_password_record(password)})
            save_users(users)
            return self.send_json(201, {"users": [public_user(u) for u in users]})

        return self.send_json(404, {"error": "Nicht gefunden."})

    def do_PUT(self):
        path = self.request_path()
        if not path.startswith("/api/player/"):
            return self.send_json(404, {"error": "Nicht gefunden."})
        if not self.require_user():
            return
        player_id = unquote(path[len("/api/player/"):])
        try:
            body = self.read_body()
            updated = normalize_player(body.get("player") or {})
            players = load_roster()
            index = next((i for i, p in enumerate(players) if str(p.get("id")) == player_id), None)
            if index is None:
                return self.send_json(404, {"error": "Spieler nicht gefunden."})
            if any(i != index and folded(p.get("character")) == folded(updated["character"]) for i, p in enumerate(players)):
                raise ValueError("Dieser Charakter ist bereits im Kader.")
            updated["id"] = player_id
            players[index] = updated
            save_roster(players)
            return self.send_json(200, {"players": players, "source": "live"})
        except ValueError as exc:
            return self.send_json(400, {"error": str(exc)})

    def do_DELETE(self):
        path = self.request_path()
        if path.startswith("/api/player/"):
            if not self.require_user():
                return
            player_id = unquote(path[len("/api/player/"):])
            players = load_roster()
            next_players = [p for p in players if str(p.get("id")) != player_id]
            if len(next_players) == len(players):
                return self.send_json(404, {"error": "Spieler nicht gefunden."})
            save_roster(next_players)
            return self.send_json(200, {"players": next_players, "source": "live"})

        if path.startswith("/api/users/"):
            current = self.require_user(admin=True)
            if not current:
                return
            user_id = unquote(path[len("/api/users/"):])
            users = load_users()
            target = next((u for u in users if u.get("id") == user_id), None)
            if not target:
                return self.send_json(404, {"error": "Benutzer nicht gefunden."})
            if target.get("role") == "admin":
                return self.send_json(400, {"error": "Der Haupt-Admin kann nicht gelöscht werden."})
            users = [u for u in users if u.get("id") != user_id]
            save_users(users)
            for token, sess in list(SESSIONS.items()):
                if sess.get("user_id") == user_id:
                    SESSIONS.pop(token, None)
            return self.send_json(200, {"users": [public_user(u) for u in users]})

        return self.send_json(404, {"error": "Nicht gefunden."})

if __name__ == "__main__":
    initialize_files()
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
