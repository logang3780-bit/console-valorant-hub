"""
Load tournament data (teams, rosters, brackets, matches, maps and player stats)
from a JSON file.

    python import_data.py imports/batch1.json --dry-run    # check the file, save nothing
    python import_data.py imports/batch1.json              # save it

Everything happens in one step: if anything in the file is wrong, nothing is saved.
Running the same file twice updates the data instead of duplicating it.
"""
import argparse
import difflib
import json
import os
import re
import sys
from datetime import datetime

import django

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "console_valorant_hub.settings")
django.setup()

from django.db import transaction
from django.utils import timezone

from league.models import (
    Bracket, BracketSeed, Event, MapResult, Match, Player, PlayerMapStat, RosterSpot, Team,
)


def slug(text):
    """'KAY/O' -> 'kayo'. Used for agents, maps, roles (forgiving about spaces and punctuation)."""
    return re.sub(r"[^a-z0-9]", "", str(text).lower())


def norm(text):
    """Case-insensitive, extra spaces ignored. Used for team names and player names."""
    return " ".join(str(text).casefold().split())


AGENTS = {slug(a): a for a, _ in PlayerMapStat.AGENT_CHOICES}
MAPS = {slug(m): m for m, _ in MapResult.MAP_CHOICES}
ROLES = {slug(r): r for r, _ in Player.ROLE_CHOICES}
STATUSES = {slug(s): s for s, _ in Match.STATUS_CHOICES}
EVENT_STATUSES = {slug(s): s for s, _ in Event.STATUS_CHOICES}
FORMATS = {slug(f): f for f, _ in Bracket.FORMAT_CHOICES}
SIDES = {slug(s): s for s, _ in Match.SIDE_CHOICES}


class Importer:
    def __init__(self):
        self.errors = []
        self.warnings = []
        self.counts = {}  # label -> [new, updated or already there]
        self.aliases = {}
        self.event = None
        self.team_by_name = {}
        self._rosters = {}

    # ---- small helpers
    def error(self, message):
        self.errors.append(message)

    def warn(self, message):
        self.warnings.append(message)

    def count(self, label, created):
        c = self.counts.setdefault(label, [0, 0])
        c[0 if created else 1] += 1

    def pick(self, value, table, what, where):
        """Match a value against a list of allowed names, with a 'did you mean' on typos."""
        key = slug(value)
        if key in table:
            return table[key]
        close = difflib.get_close_matches(key, list(table), n=1, cutoff=0.6)
        hint = f" Did you mean {table[close[0]]}?" if close else ""
        self.error(f"{where}: unknown {what} '{value}'.{hint}")
        return None

    def number(self, value, where, label, required=False):
        if value is None or value == "":
            if required:
                self.error(f"{where}: {label} is missing.")
            return None
        try:
            n = int(value)
        except (TypeError, ValueError):
            self.error(f"{where}: {label} should be a whole number, not '{value}'.")
            return None
        if n < 0:
            self.error(f"{where}: {label} can't be negative.")
            return None
        return n

    def find_team(self, name, where):
        key = norm(name or "")
        if key in self.team_by_name:
            return self.team_by_name[key]
        close = difflib.get_close_matches(key, list(self.team_by_name), n=1, cutoff=0.6)
        hint = f" Did you mean {self.team_by_name[close[0]].name}?" if close else ""
        self.error(f"{where}: no team called '{name}' in this event.{hint}")
        return None

    def refresh_teams(self):
        self.team_by_name = {norm(t.name): t for t in self.event.teams.all()}
        self._rosters = {}

    def roster(self, team):
        if team.id not in self._rosters:
            self._rosters[team.id] = {
                norm(spot.player.ign): spot.player
                for spot in team.roster.select_related("player")
            }
        return self._rosters[team.id]

    # ---- the whole file
    def run(self, data):
        if not isinstance(data, dict):
            self.error("The file should start with { and hold an object with event, teams, matches...")
            return
        self.aliases = {norm(k): v for k, v in (data.get("aliases") or {}).items()}
        if not self.load_event(data.get("event")):
            return
        self.load_teams(data.get("teams") or [])
        self.refresh_teams()
        self.load_brackets(data.get("brackets") or [])
        for i, spec in enumerate(data.get("matches") or [], start=1):
            self.load_match(i, spec)

    # ---- event
    def load_event(self, spec):
        if isinstance(spec, str):
            spec = {"name": spec}
        if not isinstance(spec, dict) or not str(spec.get("name") or "").strip():
            self.error('"event" is missing. Use "event": "Name of the event".')
            return False

        values = {}
        if spec.get("organizer"):
            values["organizer"] = spec["organizer"]
        if spec.get("status"):
            status = self.pick(spec["status"], EVENT_STATUSES, "event status", "event")
            if status:
                values["status"] = status
        for key in ("start_date", "end_date"):
            if spec.get(key):
                try:
                    values[key] = datetime.strptime(spec[key], "%Y-%m-%d").date()
                except ValueError:
                    self.error(f"event: {key} should look like 2026-12-05, not '{spec[key]}'.")
        if self.errors:
            return False

        name = spec["name"].strip()
        event = Event.objects.filter(name__iexact=name).first()
        if event is None:
            event = Event.objects.create(name=name, **values)
            self.count("events", True)
        else:
            for k, v in values.items():
                setattr(event, k, v)
            event.save()
            self.count("events", False)
        self.event = event
        return True

    # ---- teams and rosters
    def load_teams(self, specs):
        for spec in specs:
            if isinstance(spec, str):
                spec = {"name": spec}
            name = str(spec.get("name") or "").strip()
            if not name:
                self.error('A team has no "name".')
                continue
            team = self.event.teams.filter(name__iexact=name).first()
            if team is None:
                team = Team.objects.create(event=self.event, name=name, tag=str(spec.get("tag") or ""))
                self.count("teams", True)
            else:
                if spec.get("tag"):
                    team.tag = str(spec["tag"])
                    team.save()
                self.count("teams", False)
            for p in spec.get("players") or []:
                self.add_to_roster(team, {"ign": p} if isinstance(p, str) else p)

    def add_to_roster(self, team, spec):
        ign = str(spec.get("ign") or "").strip()
        if not ign:
            self.error(f"{team.name}: a player has no \"ign\".")
            return
        role = ""
        if spec.get("role"):
            role = self.pick(spec["role"], ROLES, "role", f"{team.name} / {ign}") or ""

        found = list(Player.objects.filter(ign__iexact=ign))
        if len(found) > 1:
            self.error(f"{ign}: more than one player has this name, so I can't tell which one you mean.")
            return
        if found:
            player = found[0]
            if role and not player.role:
                player.role = role
                player.save()
            self.count("players", False)
        else:
            player = Player.objects.create(ign=ign, role=role)
            self.count("players", True)

        clash = (
            RosterSpot.objects.filter(player=player, team__event=self.event)
            .exclude(team=team).select_related("team").first()
        )
        if clash:
            self.error(f"{ign} is already on {clash.team.name} in this event, so can't also be on {team.name}.")
            return
        _, created = RosterSpot.objects.get_or_create(team=team, player=player)
        self.count("roster spots", created)

    # ---- brackets and seeds
    def load_brackets(self, specs):
        for spec in specs:
            name = str(spec.get("name") or "").strip()
            if not name:
                self.error('A bracket has no "name".')
                continue
            fmt = self.pick(spec.get("format") or "single", FORMATS, "bracket format", f"bracket '{name}'")
            seed_teams = None
            if spec.get("seeds") is not None:
                seed_teams = [self.find_team(t, f"bracket '{name}' seeds") for t in spec["seeds"]]
                if None in seed_teams:
                    continue
                if len({t.id for t in seed_teams}) != len(seed_teams):
                    self.error(f"bracket '{name}': a team is listed twice in the seeds.")
                    continue
            if fmt is None:
                continue

            bracket = self.event.brackets.filter(name__iexact=name).first()
            if bracket is None:
                order = spec.get("order") or self.event.brackets.count() + 1
                bracket = Bracket.objects.create(event=self.event, name=name, format=fmt, order=order)
                self.count("brackets", True)
            else:
                bracket.format = fmt
                if spec.get("order"):
                    bracket.order = spec["order"]
                bracket.save()
                self.count("brackets", False)

            if seed_teams is not None:
                bracket.seeds.all().delete()
                for number, team in enumerate(seed_teams, start=1):
                    BracketSeed.objects.create(bracket=bracket, team=team, seed=number)
                    self.count("seeds", True)

    # ---- matches, maps and stats
    def parse_date(self, value, where):
        if not value:
            self.error(f'{where}: "date" is missing. Use something like "2026-12-05 19:00" (Eastern time).')
            return None
        for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M:%S"):
            try:
                return timezone.make_aware(datetime.strptime(value, fmt))
            except ValueError:
                continue
        self.error(f"{where}: can't read the date '{value}'. Use something like \"2026-12-05 19:00\".")
        return None

    def prepare_map(self, where, t1, t2, number, spec):
        name = self.pick(spec.get("map"), MAPS, "map", where) if spec.get("map") else None
        if not spec.get("map"):
            self.error(f'{where}: "map" is missing.')
        r1 = self.number(spec.get("team1_rounds"), where, "team1_rounds", required=True)
        r2 = self.number(spec.get("team2_rounds"), where, "team2_rounds", required=True)
        if r1 is not None and r2 is not None and max(r1, r2) < 13:
            self.warn(f"{where}: the score {r1}-{r2} has no team on 13. Is it misread?")

        rows, seen = [], set()
        for j, s in enumerate(spec.get("stats") or [], start=1):
            w = f"{where}, stat {j}"
            raw = str(s.get("player") or "").strip()
            ign = self.aliases.get(norm(raw), raw)
            player = team = None
            for t in (t1, t2):
                found = self.roster(t).get(norm(ign))
                if found:
                    player, team = found, t
                    break
            if player is None:
                pool = {**self.roster(t1), **self.roster(t2)}
                close = difflib.get_close_matches(norm(ign), list(pool), n=2, cutoff=0.6)
                hint = " Did you mean " + " or ".join(pool[c].ign for c in close) + "?" if close else ""
                self.error(f"{w}: '{raw}' isn't on {t1.name} or {t2.name}.{hint} "
                           f"(An alt account? Add it under \"aliases\".)")
                continue
            if player.id in seen:
                self.error(f"{w}: {player.ign} is listed twice on this map.")
                continue
            seen.add(player.id)
            agent = self.pick(s.get("agent"), AGENTS, "agent", f"{w} ({player.ign})")
            k = self.number(s.get("k", s.get("kills")), f"{w} ({player.ign})", "kills", required=True)
            d = self.number(s.get("d", s.get("deaths")), f"{w} ({player.ign})", "deaths", required=True)
            a = self.number(s.get("a", s.get("assists")), f"{w} ({player.ign})", "assists", required=True)
            acs = self.number(s.get("acs"), f"{w} ({player.ign})", "acs")
            fk = self.number(s.get("fk", s.get("first_kills")), f"{w} ({player.ign})", "fk")
            fd = self.number(s.get("fd", s.get("first_deaths")), f"{w} ({player.ign})", "fd")
            rows.append({"player": player, "team": team, "values": {
                "agent": agent, "kills": k, "deaths": d, "assists": a,
                "acs": acs, "first_kills": fk, "first_deaths": fd,
            }})

        for t in (t1, t2):
            mine = [r for r in rows if r["team"].id == t.id]
            if mine and len(mine) != 5:
                self.warn(f"{where}: {len(mine)} stat rows for {t.name} (usually 5).")
            agents = [r["values"]["agent"] for r in mine]
            dupes = {a for a in agents if a and agents.count(a) > 1}
            if dupes:
                self.warn(f"{where}: {t.name} has the same agent twice ({', '.join(sorted(dupes))}).")

        return {"number": number, "name": name, "r1": r1, "r2": r2, "rows": rows}

    def load_match(self, index, spec):
        where = f"matches[{index}]"
        before = len(self.errors)

        t1 = self.find_team(spec.get("team1"), where)
        t2 = self.find_team(spec.get("team2"), where)
        if t1 and t2:
            where = f"matches[{index}] ({t1.name} vs {t2.name})"
            if t1.id == t2.id:
                self.error(f"{where}: a team can't play itself.")
        when = self.parse_date(spec.get("date"), where)

        maps_spec = spec.get("maps") or []
        status = None
        status_raw = spec.get("status") or ("finished" if maps_spec else "upcoming")
        status = self.pick(status_raw, STATUSES, "status", where)

        bracket = None
        if spec.get("bracket"):
            bracket = self.event.brackets.filter(name__iexact=str(spec["bracket"]).strip()).first()
            if bracket is None:
                self.error(f"{where}: no bracket called '{spec['bracket']}' in this event.")
        side = ""
        if spec.get("side"):
            side = self.pick(spec["side"], SIDES, "side", where) or ""

        if not (t1 and t2):
            return

        prepared = []
        for n, m in enumerate(maps_spec, start=1):
            number = m.get("number", n)
            prepared.append(self.prepare_map(f"{where}, map {number}", t1, t2, number, m))
        if len(self.errors) > before:
            return

        wins1 = sum(1 for m in prepared if m["r1"] > m["r2"])
        wins2 = sum(1 for m in prepared if m["r2"] > m["r1"])
        values = {"status": status}
        if prepared or "team1_score" in spec or "team2_score" in spec:
            s1 = self.number(spec.get("team1_score", wins1), where, "team1_score")
            s2 = self.number(spec.get("team2_score", wins2), where, "team2_score")
            values.update(team1_score=s1, team2_score=s2)
            if prepared and (s1 != wins1 or s2 != wins2):
                self.warn(f"{where}: the series score {s1}-{s2} doesn't match the maps ({wins1}-{wins2}).")
        if bracket:
            values["bracket"] = bracket
        if "side" in spec:
            values["side"] = side
        if "round_label" in spec:
            values["round_label"] = str(spec["round_label"])
        for key in ("round_order", "slot"):
            if key in spec:
                values[key] = self.number(spec[key], where, key) or 0

        match, created = Match.objects.update_or_create(
            event=self.event, team1=t1, team2=t2, date=when, defaults=values,
        )
        self.count("matches", created)

        for m in prepared:
            mr, created = MapResult.objects.update_or_create(
                match=match, map_number=m["number"],
                defaults={"map_name": m["name"], "team1_rounds": m["r1"], "team2_rounds": m["r2"]},
            )
            self.count("maps", created)
            for row in m["rows"]:
                _, created = PlayerMapStat.objects.update_or_create(
                    map_result=mr, player=row["player"], defaults=row["values"],
                )
                self.count("player stat rows", created)


def main():
    parser = argparse.ArgumentParser(description="Load tournament data from a JSON file.")
    parser.add_argument("file", help="the JSON file to load")
    parser.add_argument("--dry-run", action="store_true", help="check the file and show what would happen, but save nothing")
    args = parser.parse_args()

    try:
        with open(args.file, encoding="utf-8-sig") as f:
            data = json.load(f)
    except FileNotFoundError:
        print(f"I can't find the file '{args.file}'.")
        sys.exit(1)
    except json.JSONDecodeError as e:
        print(f"That file isn't valid JSON. Problem near line {e.lineno}, column {e.colno}: {e.msg}")
        sys.exit(1)

    importer = Importer()
    try:
        with transaction.atomic():
            importer.run(data)
            if importer.errors or args.dry_run:
                transaction.set_rollback(True)
    except Exception as e:  # anything unexpected also rolls everything back
        print(f"Something unexpected went wrong: {e!r}")
        print("Nothing was saved.")
        sys.exit(1)

    for w in importer.warnings:
        print("WARNING:", w)
    if importer.errors:
        print(f"\n{len(importer.errors)} problem(s) found. Nothing was saved:\n")
        for e in importer.errors:
            print(" -", e)
        sys.exit(1)

    print("\n" + ("Dry run, nothing was saved. This is what would happen:" if args.dry_run else "Saved:"))
    for label, (new, existing) in importer.counts.items():
        print(f"  {label}: {new} new, {existing} already there or updated")
    if args.dry_run:
        print("\nRun it again without --dry-run to save.")


if __name__ == "__main__":
    main()
