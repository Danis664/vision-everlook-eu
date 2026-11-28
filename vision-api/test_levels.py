"""Focused level-cache tests. All source calls and time are simulated."""
import copy
import importlib.util
import json
import queue
import sys
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path


HERE = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location("vision_levels_test_server", HERE / "server.py")
server = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = server
SPEC.loader.exec_module(server)

NOW = 1795852800.0


def timestamp(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


def player(identifier="p1", name="Zuku Vision"):
    return {"id": identifier, "character": name, "destination": "active"}


def member(name="Zuku", surname="Vision", level=60, **changes):
    result = {
        "_id": "eu-" + name.lower() + "-" + surname.lower(),
        "url": "/de_de/character/eu/" + name.lower() + "-" + surname.lower(),
        "name": name,
        "surname": surname,
        "region": "eu",
        "level": level,
        "isOutdated": False,
        "class": {"name": "Paladin", "enum": "PALADIN", "slug": "paladin"},
    }
    result.update(changes)
    return result


def guild(*characters, max_level=60):
    return {
        "data": {
            "GameConstants": {"maxLevel": max_level},
            "Guild": {"roster": [{"character": value} for value in characters]},
        }
    }


def found(character, level=None):
    return {
        "status": "found",
        "character": {
            "name": character["name"],
            "realm": "@eu",
            "dataEnv": 16,
            "level": character["level"] if level is None else level,
            "timestamp": 1795821682,
            "armory": {
                "region": "eu",
                "surname": character["surname"],
                "id": 1676690,
                "lastModified": 1795821682,
            },
        },
    }


class Clock:
    def __init__(self):
        self.now = NOW

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class Scheduler:
    """Capture daemon work without starting a network-capable real worker."""

    def __init__(self):
        self.jobs = []
        self.lock = threading.Lock()

    def start(self, target):
        with self.lock:
            self.jobs.append(target)

    def pop(self):
        with self.lock:
            return self.jobs.pop(0)

    def run(self):
        self.pop()()

    def __len__(self):
        with self.lock:
            return len(self.jobs)


class Harness:
    def __init__(self, players=None, responses=None, wowhead=None):
        self.clock = Clock()
        self.scheduler = Scheduler()
        self.players = [player()] if players is None else players
        self.responses = [guild(member())] if responses is None else responses
        self.guild_calls = 0
        self.wowhead_calls = []
        self.wowhead = wowhead or (lambda value: found(value))
        self.service = server.LevelsService(
            roster_loader=lambda: copy.deepcopy(self.players),
            guild_fetch=self.fetch_guild,
            wowhead_fetch=self.fetch_wowhead,
            clock=self.clock,
            monotonic=self.clock,
            sleeper=self.clock.advance,
            start_thread=self.scheduler.start,
        )

    def fetch_guild(self):
        index = min(self.guild_calls, len(self.responses) - 1)
        self.guild_calls += 1
        value = self.responses[index]
        if isinstance(value, Exception):
            raise value
        return copy.deepcopy(value)

    def fetch_wowhead(self, value):
        self.wowhead_calls.append((value["name"], value["surname"]))
        return self.wowhead(copy.deepcopy(value))

    def snapshot(self):
        return self.service.snapshot()

    def ready(self):
        self.snapshot()
        self.scheduler.run()
        return self.snapshot()


class LevelsCacheTests(unittest.TestCase):
    def test_first_request_is_pending_and_concurrent_reads_are_singleflight(self):
        h = Harness()
        with ThreadPoolExecutor(max_workers=8) as pool:
            snapshots = list(pool.map(lambda _: h.snapshot(), range(24)))
        self.assertEqual(len(h.scheduler), 1)
        self.assertEqual(h.guild_calls, 0)
        for result in snapshots:
            self.assertEqual(result["status"], "refreshing")
            self.assertEqual(result["source"], "blizzard-armory")
            self.assertEqual(result["refreshSeconds"], 900)
            self.assertEqual(result["levels"]["p1"]["status"], "pending")
            self.assertIsNone(result["levels"]["p1"]["level"])
        h.scheduler.run()
        ready = h.snapshot()
        self.assertEqual(ready["status"], "ok")
        self.assertEqual(ready["levels"]["p1"]["level"], 60)
        self.assertEqual(ready["levels"]["p1"]["comparison"]["status"], "match")
        self.assertEqual(h.guild_calls, 1)
        self.assertEqual(len(h.scheduler), 0)

    def test_cache_ttl_does_not_fetch_on_each_poll(self):
        h = Harness()
        ready = h.ready()
        for _ in range(20):
            h.snapshot()
        self.assertEqual(h.guild_calls, 1)
        self.assertEqual(len(h.scheduler), 0)
        h.clock.now = timestamp(ready["checkedAt"]) + 899
        h.snapshot()
        self.assertEqual(len(h.scheduler), 0)
        h.clock.advance(2)
        h.snapshot()
        self.assertEqual(len(h.scheduler), 1)
        h.scheduler.run()
        self.assertEqual(h.guild_calls, 2)

    def test_guild_levels_are_published_before_slow_comparisons(self):
        entered, release = threading.Event(), threading.Event()

        def delayed(character):
            entered.set()
            if not release.wait(5):
                raise RuntimeError("test comparison was not released")
            return found(character)

        h = Harness(wowhead=delayed)
        h.snapshot()
        worker = threading.Thread(target=h.scheduler.pop(), daemon=True)
        worker.start()
        replies = queue.Queue()
        try:
            self.assertTrue(entered.wait(2), "background comparison did not start")
            reader = threading.Thread(target=lambda: replies.put(h.snapshot()), daemon=True)
            reader.start()
            result = replies.get(timeout=1)
            self.assertEqual(result["levels"]["p1"]["level"], 60)
            self.assertEqual(result["levels"]["p1"]["status"], "ok")
            self.assertEqual(h.guild_calls, 1)
            self.assertEqual(len(h.scheduler), 0)
        finally:
            release.set()
            worker.join(timeout=3)
        self.assertFalse(worker.is_alive())

    def test_strict_unicode_full_names_and_parenthetical_name_key(self):
        h = Harness(
            players=[
                player("full", "  Baggl   Ba\u0308renherz (Raid)  "),
                player("wrong", "Baggl Barenherz"),
                player("short", "Baggl"),
            ],
            responses=[guild(member("Baggl", "Bärenherz", 41))],
        )
        result = h.ready()["levels"]
        self.assertEqual(result["full"]["nameKey"], "baggl bärenherz (raid)")
        self.assertEqual(result["full"]["character"], "Baggl Bärenherz")
        self.assertEqual(result["full"]["level"], 41)
        self.assertIn("baggl-b%C3%A4renherz", result["full"]["armoryUrl"])
        self.assertEqual(result["wrong"]["status"], "not_found")
        self.assertEqual(result["short"]["status"], "missing_name")
        self.assertIsNone(result["wrong"]["level"])
        self.assertIsNone(result["short"]["level"])
        self.assertEqual(len(h.wowhead_calls), 1)

    def test_duplicate_full_source_name_is_ambiguous(self):
        h = Harness(responses=[guild(member(level=59), member(level=60))])
        result = h.ready()["levels"]["p1"]
        self.assertEqual(result["status"], "ambiguous")
        self.assertIsNone(result["level"])
        self.assertEqual(h.wowhead_calls, [])

    def test_multiple_trailing_notes_match_but_middle_parentheses_do_not(self):
        h = Harness(players=[
            player("trailing", "Zuku Vision (alt) (zweite Notiz)"),
            player("middle", "Zuku (alt) Vision"),
        ])
        result = h.ready()["levels"]
        self.assertEqual(result["trailing"]["level"], 60)
        self.assertEqual(
            result["trailing"]["nameKey"], "zuku vision (alt) (zweite notiz)"
        )
        self.assertEqual(result["middle"]["status"], "not_found")
        self.assertIsNone(result["middle"]["level"])
        self.assertEqual(result["middle"]["nameKey"], "zuku (alt) vision")

    def test_name_change_cannot_reuse_previous_players_level(self):
        h = Harness(responses=[guild(member(), member("Xano", "Veyr", 38))])
        self.assertEqual(h.ready()["levels"]["p1"]["level"], 60)
        h.players[0]["character"] = "Other Person"
        changed = h.snapshot()["levels"]["p1"]
        self.assertEqual(changed["nameKey"], "other person")
        self.assertIsNone(changed["level"])
        h.players[0]["character"] = "Xano Veyr"
        changed_again = h.snapshot()["levels"]["p1"]
        self.assertEqual(changed_again["level"], 38)
        self.assertEqual(changed_again["nameKey"], "xano veyr")
        self.assertEqual(h.guild_calls, 1)

    def test_source_failure_retains_stale_value_then_hides_after_24_hours(self):
        failure = server.LevelSourceError("unavailable")
        h = Harness(responses=[guild(member(level=55)), failure])
        ready = h.ready()
        checked_at = ready["levels"]["p1"]["checkedAt"]
        h.clock.advance(901)
        h.snapshot()
        h.scheduler.run()
        stale = h.snapshot()
        self.assertEqual(stale["status"], "error")
        self.assertEqual(stale["levels"]["p1"]["level"], 55)
        self.assertEqual(stale["levels"]["p1"]["status"], "stale")
        self.assertEqual(stale["levels"]["p1"]["checkedAt"], checked_at)
        self.assertEqual(len(h.scheduler), 0)
        h.clock.now = timestamp(checked_at) + 86401
        expired = h.snapshot()
        self.assertIsNone(expired["levels"]["p1"]["level"])
        h.scheduler.run()
        self.assertIsNone(h.snapshot()["levels"]["p1"]["level"])

    def test_failures_use_exponential_bounded_backoff(self):
        h = Harness(responses=[server.LevelSourceError("unavailable")])
        previous = 0
        for attempt in range(9):
            h.snapshot()
            self.assertEqual(len(h.scheduler), 1)
            h.scheduler.run()
            failed = h.snapshot()
            delay = timestamp(failed["nextUpdateAt"]) - h.clock()
            self.assertGreaterEqual(delay, 60)
            self.assertLessEqual(delay, 3600)
            self.assertGreaterEqual(delay, previous)
            self.assertEqual(len(h.scheduler), 0)
            self.assertIsNone(failed["levels"]["p1"]["level"])
            h.clock.advance(delay - 1)
            h.snapshot()
            self.assertEqual(len(h.scheduler), 0)
            h.clock.advance(2)
            previous = delay
        self.assertEqual(previous, 3600)

    def test_retry_after_is_not_shortened_by_default_backoff(self):
        h = Harness(responses=[server.LevelSourceError("throttled", retry_after=7200)])
        h.snapshot()
        h.scheduler.run()
        failed = h.snapshot()
        self.assertGreaterEqual(timestamp(failed["nextUpdateAt"]) - h.clock(), 7200)
        h.clock.advance(3601)
        h.snapshot()
        self.assertEqual(len(h.scheduler), 0)

    def test_upstream_outdated_does_not_create_or_replace_a_trusted_level(self):
        initial = Harness(responses=[guild(member(level=60, isOutdated=True))])
        self.assertIsNone(initial.ready()["levels"]["p1"]["level"])
        h = Harness(responses=[
            guild(member(level=55)),
            guild(member(level=60, isOutdated=True)),
        ])
        original = h.ready()["levels"]["p1"]
        h.clock.advance(901)
        h.snapshot()
        h.scheduler.run()
        stale = h.snapshot()["levels"]["p1"]
        self.assertEqual(stale["level"], 55)
        self.assertEqual(stale["status"], "stale")
        self.assertEqual(stale["checkedAt"], original["checkedAt"])

    def test_wowhead_difference_does_not_replace_blizzard_level(self):
        h = Harness(
            responses=[guild(member("Xano", "Veyr", 38))],
            players=[player(name="Xano Veyr")],
            wowhead=lambda value: found(value, level=40),
        )
        result = h.ready()["levels"]["p1"]
        self.assertEqual(result["level"], 38)
        self.assertEqual(result["comparison"]["status"], "different")
        self.assertEqual(result["comparison"]["level"], 40)

    def test_wowhead_professions_are_published_by_existing_comparison(self):
        def lookup(character):
            payload = found(character)
            payload["character"]["skills"] = {"164": 260, "185": 1, "186": 300}
            payload["character"]["skillMax"] = {"164": 300, "185": 75, "186": 300}
            return payload

        h = Harness(wowhead=lookup)
        result = h.ready()["levels"]["p1"]
        self.assertEqual(result["level"], 60)
        self.assertEqual(result["comparison"]["status"], "match")
        self.assertEqual(result["comparison"]["professions"], [
            {"name": "Schmiedekunst", "skill": 260, "maxSkill": 300},
            {"name": "Bergbau", "skill": 300, "maxSkill": 300},
        ])
        self.assertEqual(h.wowhead_calls, [("Zuku", "Vision")])
        self.assertNotIn("professions", h.players[0])
        h.players[0]["character"] = "Other Player"
        self.assertNotIn("professions", h.snapshot()["levels"]["p1"]["comparison"])

    def test_wowhead_not_found_keeps_blizzard_value_and_no_zero(self):
        h = Harness(wowhead=lambda _: {"status": "notFound"})
        result = h.ready()["levels"]["p1"]
        self.assertEqual(result["level"], 60)
        self.assertEqual(result["comparison"]["status"], "unavailable")
        self.assertIsNone(result["comparison"]["level"])

    def test_comparison_rate_limit_stops_batch_and_resumes_without_guild_refetch(self):
        calls = []

        def lookup(value):
            calls.append(value["name"])
            if len(calls) == 1:
                raise server.LevelSourceError("throttled", retry_after=600, stop_batch=True)
            return found(value)

        characters = [member("Alpha"), member("Beta"), member("Gamma")]
        h = Harness(
            players=[player(str(i), value["name"] + " Vision") for i, value in enumerate(characters)],
            responses=[guild(*characters)],
            wowhead=lookup,
        )
        ready = h.ready()
        self.assertEqual(len(calls), 1)
        self.assertTrue(all(value["level"] == 60 for value in ready["levels"].values()))
        h.clock.advance(599)
        h.snapshot()
        self.assertEqual(len(h.scheduler), 0)
        h.clock.advance(2)
        h.snapshot()
        self.assertEqual(len(h.scheduler), 1)
        h.scheduler.run()
        self.assertGreater(len(calls), 1)
        self.assertEqual(h.guild_calls, 1)

    def test_comparison_batch_limit_and_continuation_keep_guild_ttl(self):
        characters = [member("Member" + str(i)) for i in range(80)]
        h = Harness(
            players=[player(str(i), value["name"] + " Vision") for i, value in enumerate(characters)],
            responses=[guild(*characters)],
        )
        h.ready()
        first_batch = len(h.wowhead_calls)
        self.assertGreater(first_batch, 0)
        self.assertLessEqual(first_batch, 60)
        self.assertLess(first_batch, 80)
        h.clock.advance(61)
        h.snapshot()
        self.assertEqual(len(h.scheduler), 1)
        h.scheduler.run()
        self.assertGreater(len(h.wowhead_calls), first_batch)
        self.assertEqual(len(set(h.wowhead_calls)), len(h.wowhead_calls))
        self.assertEqual(h.guild_calls, 1)

    def test_shared_full_name_comparison_is_deduplicated(self):
        h = Harness(players=[player("p1"), player("p2", "Zuku Vision (Alias)")])
        result = h.ready()
        self.assertEqual(len(h.wowhead_calls), 1)
        self.assertEqual(result["levels"]["p1"]["level"], 60)
        self.assertEqual(result["levels"]["p2"]["level"], 60)

    def test_current_sanitized_fixtures_have_exactly_48_full_name_matches(self):
        characters = json.loads((HERE / "blizzard_guild_levels.fixture.json").read_text())
        players = json.loads((HERE / "roster-names.json").read_text())
        h = Harness(players=players, responses=[guild(*characters)], wowhead=lambda _: {"status": "notFound"})
        result = h.ready()
        values = list(result["levels"].values())
        self.assertEqual(len(values), 109)
        self.assertEqual(sum(value["level"] is not None for value in values), 48)
        self.assertEqual(sum(value["level"] is None for value in values), 61)
        self.assertEqual(len(h.wowhead_calls), 48)


class SourceParserTests(unittest.TestCase):
    def test_blizzard_invalid_or_empty_snapshot_is_rejected(self):
        invalid = [
            {},
            {"data": {"Guild": None}},
            guild(),
            {"errors": [{"message": "not available"}], **guild(member())},
            guild(member(level=True)),
            guild(member(level=0)),
            guild(member(level=1001), max_level=2000),
            guild(member(level=61), max_level=60),
            guild(member(surname="")),
            guild(member(isOutdated="false")),
            {"data": {"Guild": {"roster": [{"character": None}]}}},
        ]
        for payload in invalid:
            with self.subTest(payload=payload):
                with self.assertRaises((ValueError, server.LevelSourceError)):
                    server.parse_blizzard_guild(payload)

    def test_wowhead_source_timestamp_is_distinct_from_check_time(self):
        character = member()
        result = server.parse_wowhead_result(found(character), character, NOW)
        self.assertEqual(result["status"], "match")
        self.assertEqual(timestamp(result["checkedAt"]), NOW)
        self.assertEqual(timestamp(result["sourceUpdatedAt"]), 1795821682)
        self.assertNotEqual(result["checkedAt"], result["sourceUpdatedAt"])

    def test_wowhead_invalid_profession_fields_do_not_affect_level_comparison(self):
        character = member()
        for skills in (
            None, [], {}, {"129": 53, "185": 150, "356": 172}, {"164": 0},
            {"164": 250, "182": False}, {"164": "250"}, {"164": -1},
            {"164": 250, "182": 210, "186": 300},
        ):
            with self.subTest(skills=skills):
                payload = found(character)
                payload["character"]["skills"] = skills
                result = server.parse_wowhead_result(payload, character, NOW)
                self.assertEqual(result["status"], "match")
                self.assertNotIn("professions", result)

    def test_wowhead_profession_skill_does_not_require_a_valid_maximum(self):
        character = member()
        for maximum in (None, 75, True, "150"):
            with self.subTest(maximum=maximum):
                payload = found(character)
                payload["character"]["skills"] = {"164": 0, "186": 117}
                payload["character"]["skillMax"] = {"186": maximum}
                result = server.parse_wowhead_result(payload, character, NOW)
                self.assertEqual(result["professions"], [
                    {"name": "Bergbau", "skill": 117, "maxSkill": None},
                ])

    def test_wowhead_rejects_wrong_name_surname_region_and_environment(self):
        character = member("Styæ", "Venenum", 38)
        cases = []
        bad = found(character)
        bad["character"]["name"] = "Styae"
        cases.append(bad)
        bad = found(character)
        bad["character"]["armory"]["surname"] = "Toxic"
        cases.append(bad)
        bad = found(character)
        bad["character"]["armory"]["region"] = "us"
        cases.append(bad)
        bad = found(character)
        bad["character"]["dataEnv"] = 1
        cases.append(bad)
        bad = found(character)
        bad["character"]["level"] = True
        cases.append(bad)
        for payload in cases:
            with self.subTest(payload=payload):
                payload["character"]["skills"] = {"164": 260, "186": 300}
                result = server.parse_wowhead_result(payload, character, NOW)
                self.assertEqual(result["status"], "unavailable")
                self.assertIsNone(result["level"])
                self.assertNotIn("professions", result)

    def test_wowhead_accepts_equivalent_nfc_without_removing_accents(self):
        character = member("Baggl", "Bärenherz", 41)
        payload = found(character)
        payload["character"]["armory"]["surname"] = "Ba\u0308renherz"
        result = server.parse_wowhead_result(payload, character, NOW)
        self.assertEqual(result["status"], "match")

    def test_wowhead_float_environment_is_an_identity_mismatch(self):
        character = member()
        payload = found(character)
        payload["character"]["dataEnv"] = 16.0
        result = server.parse_wowhead_result(payload, character, NOW)
        self.assertEqual(result["status"], "unavailable")
        self.assertEqual(result["reason"], "identity_mismatch")
        self.assertIsNone(result["level"])

    def test_wowhead_invalid_source_epoch_uses_valid_fallback_or_none(self):
        character = member()
        for invalid_epoch in (0, -1):
            with self.subTest(epoch=invalid_epoch):
                payload = found(character)
                payload["character"]["armory"]["lastModified"] = invalid_epoch
                result = server.parse_wowhead_result(payload, character, NOW)
                self.assertEqual(timestamp(result["sourceUpdatedAt"]), 1795821682)
                payload["character"]["timestamp"] = invalid_epoch
                result = server.parse_wowhead_result(payload, character, NOW)
                self.assertIsNone(result["sourceUpdatedAt"])

    def test_wowhead_non_found_statuses_never_produce_a_level(self):
        for status in ("notFound", "invalid", "unavailable"):
            with self.subTest(status=status):
                result = server.parse_wowhead_result({"status": status}, member(), NOW)
                self.assertEqual(result["status"], "unavailable")
                self.assertIsNone(result["level"])

    def test_json_throttled_stops_batch(self):
        with self.assertRaises(server.LevelSourceError) as caught:
            server.parse_wowhead_result({"status": "throttled"}, member(), NOW)
        self.assertTrue(caught.exception.stop_batch)


class BlizzardProfessionFallbackTests(unittest.TestCase):
    profile_updated = 1795821682

    @classmethod
    def profile(cls, character=None, **changes):
        character = character or member()
        data = {
            "name": character["name"],
            "surname": character["surname"],
            "slug": character["_id"][3:],
            "region": "eu",
            "guild": {"name": "Vision", "slug": "vision", "region": "eu"},
            "isOutdated": False,
            "lastUpdatedTimestamp": {
                "epoch": cls.profile_updated * 1000,
                "iso8601": server._level_iso(cls.profile_updated),
            },
            "professions": {
                "primaries": [
                    {"id": 186, "tiers": [{"id": 2946, "skillPoints": 117, "maxSkillPoints": 150}]},
                    {"id": 164, "tiers": [{"id": 2938, "skillPoints": 91, "maxSkillPoints": 150}]},
                ],
                "secondaries": [{"id": 185, "tiers": [{"skillPoints": 42, "maxSkillPoints": 75}]}],
            },
        }
        return {**data, **changes}

    @staticmethod
    def page(character):
        return (
            '<script id="character-profile-mount-initial-state">'
            + "var characterProfileInitialState = "
            + json.dumps({"character": character})
            + ";</script>"
        )

    @staticmethod
    def entries(service, scheduler):
        service.snapshot()
        scheduler.run()
        return service.snapshot()["levels"]

    def service(self, wowhead, profession, players=None, characters=None):
        clock = Clock()
        scheduler = Scheduler()
        players = [player()] if players is None else players
        characters = [member()] if characters is None else characters
        service = server.LevelsService(
            roster_loader=lambda: copy.deepcopy(players),
            guild_fetch=lambda: guild(*characters),
            wowhead_fetch=wowhead,
            profession_fetch=profession,
            clock=clock,
            monotonic=clock,
            sleeper=clock.advance,
            start_thread=scheduler.start,
        )
        return service, scheduler

    def assert_profile_values(self, result):
        self.assertEqual(result["source"], "blizzard-armory")
        self.assertEqual(timestamp(result["sourceUpdatedAt"]), self.profile_updated)
        self.assertEqual({value["name"]: (value["skill"], value["maxSkill"]) for value in result["professions"]}, {
            "Bergbau": (117, 150),
            "Schmiedekunst": (91, 150),
        })

    def test_profile_reads_only_primary_professions_and_keeps_actual_caps(self):
        result = server.parse_blizzard_profession_profile(self.page(self.profile()), member())
        self.assert_profile_values(result)

    def test_profile_rejects_identity_and_outdated_payloads(self):
        for changes in (
            {"name": "Other"},
            {"surname": "Other"},
            {"slug": "zuku-other"},
            {"region": "us"},
            {"guild": {"name": "Vision", "region": "eu", "slug": "other"}},
            {"guild": {"name": "Vision", "region": "us", "slug": "vision"}},
            {"isOutdated": True},
        ):
            with self.subTest(changes=changes):
                result = server.parse_blizzard_profession_profile(self.page(self.profile(**changes)), member())
                self.assertIsNone(result)

    def test_profile_rejects_missing_script_or_malformed_json(self):
        for html in (
            self.page(self.profile()).replace("character-profile-mount-initial-state", "other-script"),
            '<script id="character-profile-mount-initial-state">var characterProfileInitialState = {;</script>',
        ):
            with self.subTest(html_length=len(html)):
                self.assertIsNone(server.parse_blizzard_profession_profile(html, member()))

    def test_fallback_runs_for_wowhead_rejection_or_throttle_and_keeps_level(self):
        for status, reason in (("notFound", "not_found"), ("throttled", "throttled")):
            with self.subTest(status=status):
                requested = []
                players = [player(), player("p2", "Zuku")]

                def fetch(character):
                    requested.append((character["name"], character["surname"]))
                    return server.parse_blizzard_profession_profile(self.page(self.profile(character)), character)

                service, scheduler = self.service(lambda _: {"status": status}, fetch, players=players)
                entries = self.entries(service, scheduler)
                self.assertEqual(requested, [("Zuku", "Vision")])
                self.assertEqual(entries["p1"]["level"], 60)
                self.assertEqual(entries["p1"]["comparison"]["reason"], reason)
                self.assert_profile_values(entries["p1"]["professionProfile"])
                self.assertNotIn("professionProfile", entries["p2"])
                players[0]["character"] = "Unrelated Character"
                self.assertNotIn("professionProfile", service.snapshot()["levels"]["p1"])

    def test_fallback_skips_complete_wowhead_pair(self):
        requested = []

        def wowhead(character):
            payload = found(character)
            payload["character"]["skills"] = {"164": 260, "186": 300}
            payload["character"]["skillMax"] = {"164": 300, "186": 300}
            return payload

        service, scheduler = self.service(wowhead, requested.append)
        entry = self.entries(service, scheduler)["p1"]
        self.assertEqual(requested, [])
        self.assertNotIn("professionProfile", entry)
        self.assertEqual(len(entry["comparison"]["professions"]), 2)

    def test_fallback_checks_active_first_and_handles_a_partial_wowhead_pair(self):
        requested = []

        def wowhead(character):
            payload = found(character)
            payload["character"]["skills"] = {"186": 117}
            return payload

        def fetch(character):
            requested.append(character["name"])
            return server.parse_blizzard_profession_profile(self.page(self.profile(character)), character)

        players = [player("p0", "Mali Vision"), player()]
        players[0]["destination"] = "pause"
        service, scheduler = self.service(wowhead, fetch, players=players, characters=[member("Mali"), member()])
        entries = self.entries(service, scheduler)
        self.assertEqual(requested, ["Zuku", "Mali"])
        self.assertEqual(len(entries["p1"]["comparison"]["professions"]), 1)
        self.assert_profile_values(entries["p1"]["professionProfile"])

    def test_fallback_error_preserves_existing_level_comparison(self):
        def fetch(_):
            raise server.LevelSourceError("http_429", retry_after=120, stop_batch=True)

        service, scheduler = self.service(found, fetch)
        entry = self.entries(service, scheduler)["p1"]
        self.assertEqual(entry["level"], 60)
        self.assertEqual(entry["comparison"]["status"], "match")
        self.assertNotIn("professionProfile", entry)


if __name__ == "__main__":
    unittest.main(verbosity=2)
