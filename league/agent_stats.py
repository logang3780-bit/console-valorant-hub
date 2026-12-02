import re
from collections import Counter, defaultdict

from django.templatetags.static import static

from .models import PlayerMapStat


def agent_slug(name):
    """'KAY/O' -> 'kayo'"""
    return re.sub(r"[^a-z0-9]", "", name.lower())


def agent_icon(agent):
    """URL of an agent's image: 'KAY/O' -> .../agents/kayo.png"""
    return static(f"league/agents/{agent_slug(agent)}.png")


AGENT_BY_SLUG = {agent_slug(code): code for code, _label in PlayerMapStat.AGENT_CHOICES}


def _bucket():
    return {
        "picks": 0, "games": 0, "wins": 0, "nm_games": 0, "nm_wins": 0,
        "kills": 0, "deaths": 0, "assists": 0, "acs_sum": 0, "acs_n": 0,
    }


def _add(bucket, row, side, mirror):
    bucket["picks"] += 1
    bucket["kills"] += row.kills
    bucket["deaths"] += row.deaths
    bucket["assists"] += row.assists
    if row.acs is not None:
        bucket["acs_sum"] += row.acs
        bucket["acs_n"] += 1
    if side["decided"]:
        bucket["games"] += 1
        if side["won"]:
            bucket["wins"] += 1
        if not mirror:
            bucket["nm_games"] += 1
            if side["won"]:
                bucket["nm_wins"] += 1


def _finish(agent, b, total_sides):
    picks = b["picks"]
    return {
        "agent": agent,
        "slug": agent_slug(agent),
        "icon": agent_icon(agent),
        "picks": picks,
        "pick_rate": 100 * picks / total_sides if total_sides else 0,
        "games": b["games"],
        "win_rate": 100 * b["wins"] / b["games"] if b["games"] else None,
        "nm_games": b["nm_games"],
        "nm_win_rate": 100 * b["nm_wins"] / b["nm_games"] if b["nm_games"] else None,
        "kd": round(b["kills"] / b["deaths"], 2) if b["deaths"] else float(b["kills"]),
        "acs": b["acs_sum"] / b["acs_n"] if b["acs_n"] else None,
        "avg_k": b["kills"] / picks,
        "avg_d": b["deaths"] / picks,
        "avg_a": b["assists"] / picks,
    }


def _table(buckets, total_sides):
    """Agents sorted by pick rate (most picked first)."""
    rows = [_finish(agent, b, total_sides) for agent, b in buckets.items()]
    rows.sort(key=lambda r: (-r["picks"], r["agent"]))
    return rows


def compute(event=None):
    """
    Agent stats for every map with player stats entered (optionally one event only).

    A "side" is one team on one map. Pick rate = picks / sides. A game is a "mirror"
    when the other team also played that agent on that map.
    """
    qs = (
        PlayerMapStat.objects
        .filter(team__isnull=False)
        .select_related("map_result__match", "player")
    )
    if event is not None:
        qs = qs.filter(map_result__match__event=event)

    sides = {}
    for s in qs:
        mr = s.map_result
        match = mr.match
        is_team1 = s.team_id == match.team1_id
        mine = mr.team1_rounds if is_team1 else mr.team2_rounds
        theirs = mr.team2_rounds if is_team1 else mr.team1_rounds
        other_team = match.team2_id if is_team1 else match.team1_id
        key = (mr.id, s.team_id)
        side = sides.get(key)
        if side is None:
            side = sides[key] = {
                "map_name": mr.map_name.strip(),
                "opp_key": (mr.id, other_team),
                "decided": mine != theirs,   # 0-0 or a tie means no result entered
                "won": mine > theirs,
                "rows": [],
            }
        side["rows"].append(s)

    for side in sides.values():
        side["agents"] = {r.agent for r in side["rows"]}

    overall = defaultdict(_bucket)
    by_map = defaultdict(lambda: defaultdict(_bucket))
    for side in sides.values():
        opp = sides.get(side["opp_key"])
        opp_agents = opp["agents"] if opp else set()
        for r in side["rows"]:
            mirror = r.agent in opp_agents
            _add(overall[r.agent], r, side, mirror)
            _add(by_map[side["map_name"]][r.agent], r, side, mirror)

    map_sides = Counter(side["map_name"] for side in sides.values())
    map_ids = defaultdict(set)
    for (map_id, _team), side in sides.items():
        map_ids[side["map_name"]].add(map_id)

    return {
        "sides": sides,
        "overall": _table(overall, len(sides)),
        "maps": {m: _table(by_map[m], map_sides[m]) for m in by_map},
        "maps_played": {m: len(ids) for m, ids in map_ids.items()},
        "maps_total": len({map_id for map_id, _team in sides}),
    }


def agent_breakdown(data, agent):
    """One agent's overall line, its line on each map, and its best players."""
    overall = next((r for r in data["overall"] if r["agent"] == agent), None)

    per_map = []
    for map_name, rows in data["maps"].items():
        row = next((r for r in rows if r["agent"] == agent), None)
        if row:
            per_map.append({**row, "map_name": map_name})
    per_map.sort(key=lambda r: (-r["picks"], r["map_name"]))

    players = {}
    for side in data["sides"].values():
        for r in side["rows"]:
            if r.agent != agent:
                continue
            p = players.setdefault(r.player_id, {
                "player_id": r.player_id, "ign": r.player.ign,
                "maps": 0, "kills": 0, "deaths": 0, "acs_sum": 0, "acs_n": 0,
            })
            p["maps"] += 1
            p["kills"] += r.kills
            p["deaths"] += r.deaths
            if r.acs is not None:
                p["acs_sum"] += r.acs
                p["acs_n"] += 1
    top_players = []
    for p in players.values():
        top_players.append({
            "player_id": p["player_id"],
            "ign": p["ign"],
            "maps": p["maps"],
            "kd": round(p["kills"] / p["deaths"], 2) if p["deaths"] else float(p["kills"]),
            "acs": p["acs_sum"] / p["acs_n"] if p["acs_n"] else None,
        })
    top_players.sort(key=lambda p: (-p["maps"], -p["kd"], p["ign"]))

    return {"overall": overall, "per_map": per_map, "players": top_players[:10]}
