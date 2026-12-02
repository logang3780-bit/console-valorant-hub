from urllib.parse import urlencode

from django.db.models import Avg, Count, Q, Sum
from django.http import Http404
from django.shortcuts import get_object_or_404, render
from django.urls import reverse

from .agent_stats import (
    AGENT_BY_SLUG, agent_breakdown, agent_icon, compute as compute_agent_stats,
)
from .models import Event, Match, Player, PlayerMapStat, Team


# ---------------------------------------------------------------- home / events

def home(request):
    events = list(Event.objects.all())  # newest first

    # Which event? ?event=3 picks one, ?event=all shows everything.
    # With no choice, default to an ongoing event, else the newest one.
    raw = request.GET.get("event")
    show_all = raw == "all"
    selected = None
    if raw and raw.isdigit():
        selected = next((e for e in events if e.pk == int(raw)), None)
    if selected is None and not show_all:
        selected = next((e for e in events if e.status == "ongoing"), None) or (events[0] if events else None)

    matches = Match.objects.select_related("team1", "team2")
    if selected:
        matches = matches.filter(event=selected)

    context = {
        "events": events,
        "selected": selected,
        "live": matches.filter(status="live"),
        "upcoming": matches.filter(status="upcoming").order_by("date")[:10],
        "recent": matches.filter(status="finished")[:10],
    }
    return render(request, "league/home.html", context)


def events_list(request):
    events = Event.objects.annotate(
        team_count=Count("teams", distinct=True),
        match_count=Count("matches", distinct=True),
    )
    return render(request, "league/events_list.html", {"events": events})


SIDE_ORDER = ["", "upper", "lower", "grand"]
SIDE_NAMES = {"": "", "upper": "Upper bracket", "lower": "Lower bracket", "grand": "Grand final"}


def build_blocks(matches):
    """
    Group a bracket's matches by side (upper / lower / grand), then by round.
    Each round also says how to draw its connector lines:
      "pair"     the next round has half as many matches (two matches feed one)
      "straight" the next round has the same number of matches (one feeds one)
      ""         no lines
    """
    by_side = {}
    for m in matches:
        by_side.setdefault(m.side, []).append(m)

    blocks = []
    for side in sorted(by_side, key=lambda s: SIDE_ORDER.index(s) if s in SIDE_ORDER else 99):
        rounds = {}
        for m in sorted(by_side[side], key=lambda m: (m.slot, m.date, m.id)):
            r = rounds.setdefault(m.round_order, {"label": m.round_label, "matches": []})
            if not r["label"] and m.round_label:
                r["label"] = m.round_label
            r["matches"].append(m)
        ordered = [rounds[k] for k in sorted(rounds)]

        for i, r in enumerate(ordered):
            nxt = ordered[i + 1] if i + 1 < len(ordered) else None
            n = len(r["matches"])
            nn = len(nxt["matches"]) if nxt else 0
            if nxt and nn * 2 == n:
                r["out"] = "pair"
            elif nxt and nn == n:
                r["out"] = "straight"
            else:
                r["out"] = ""
            r["has_in"] = i > 0 and ordered[i - 1]["out"] != ""
        blocks.append({"name": SIDE_NAMES.get(side, side), "rounds": ordered})
    return blocks


def build_standings(matches, seeded_teams):
    """Wins, losses and map differential for a round robin / group bracket."""
    table = {}

    def row(team):
        return table.setdefault(team.id, {"team": team, "w": 0, "l": 0, "mw": 0, "ml": 0})

    for t in seeded_teams:
        row(t)
    for m in matches:
        a, b = row(m.team1), row(m.team2)
        if m.status != "finished":
            continue
        a["mw"] += m.team1_score
        a["ml"] += m.team2_score
        b["mw"] += m.team2_score
        b["ml"] += m.team1_score
        if m.team1_score > m.team2_score:
            a["w"] += 1
            b["l"] += 1
        elif m.team2_score > m.team1_score:
            b["w"] += 1
            a["l"] += 1

    rows = list(table.values())
    for r in rows:
        r["diff"] = r["mw"] - r["ml"]
    rows.sort(key=lambda r: (-r["w"], -r["diff"], r["team"].name))
    return rows


def event_detail(request, pk):
    event = get_object_or_404(Event, pk=pk)
    matches = event.matches.select_related("team1", "team2")

    brackets = []
    for b in event.brackets.prefetch_related("seeds__team"):
        seeds = list(b.seeds.all())
        seed_of = {s.team_id: s.seed for s in seeds}
        ms = list(b.matches.select_related("team1", "team2").order_by("date", "id"))
        for m in ms:
            m.seed1 = seed_of.get(m.team1_id)
            m.seed2 = seed_of.get(m.team2_id)
        is_table = b.format == "round_robin"
        brackets.append({
            "obj": b,
            "seeds": seeds,
            "matches": ms,
            "is_table": is_table,
            "blocks": [] if is_table else build_blocks(ms),
            "standings": build_standings(ms, [s.team for s in seeds]) if is_table else [],
        })

    tab = request.GET.get("tab")
    if tab not in ("matches", "bracket", "teams"):
        tab = "bracket" if any(b["matches"] or b["seeds"] for b in brackets) else "matches"

    context = {
        "event": event,
        "tab": tab,
        "brackets": brackets,
        "upcoming": matches.filter(status__in=["upcoming", "live"]).order_by("date"),
        "results": matches.filter(status="finished"),
        "teams": event.teams.order_by("name"),
    }
    return render(request, "league/event_detail.html", context)


# ---------------------------------------------------------------- agent stats

def _selected_event(request):
    raw = request.GET.get("event")
    if raw and raw.isdigit():
        return Event.objects.filter(pk=int(raw)).first()
    return None


def _qs(**params):
    params = {k: v for k, v in params.items() if v}
    return "?" + urlencode(params) if params else ""


def _event_chips(request, event, **keep):
    chips = [{
        "label": "All events",
        "url": request.path + _qs(**keep),
        "active": event is None,
    }]
    for e in Event.objects.all():
        chips.append({
            "label": e.name,
            "url": request.path + _qs(event=e.pk, **keep),
            "active": event is not None and e.pk == event.pk,
        })
    return chips


def agents_overview(request):
    event = _selected_event(request)
    event_id = event.pk if event else None
    data = compute_agent_stats(event)

    map_name = request.GET.get("map")
    if map_name not in data["maps"]:
        map_name = None
    rows = data["maps"][map_name] if map_name else data["overall"]

    for r in rows:
        r["url"] = reverse("league:agent_detail", args=[r["slug"]]) + _qs(event=event_id)

    map_tabs = [{
        "label": "All maps",
        "count": data["maps_total"],
        "url": request.path + _qs(event=event_id),
        "active": map_name is None,
    }]
    for m in sorted(data["maps"], key=lambda m: (-data["maps_played"][m], m)):
        map_tabs.append({
            "label": m,
            "count": data["maps_played"][m],
            "url": request.path + _qs(event=event_id, map=m),
            "active": m == map_name,
        })

    context = {
        "rows": rows,
        "map_tabs": map_tabs,
        "event_chips": _event_chips(request, event, map=map_name),
        "map_name": map_name,
        "maps_in_view": data["maps_played"][map_name] if map_name else data["maps_total"],
    }
    return render(request, "league/agents_list.html", context)


def agent_detail(request, slug):
    agent = AGENT_BY_SLUG.get(slug)
    if agent is None:
        raise Http404("No such agent")

    event = _selected_event(request)
    data = compute_agent_stats(event)
    info = agent_breakdown(data, agent)

    context = {
        "agent": agent,
        "icon": agent_icon(agent),
        "overall": info["overall"],
        "per_map": info["per_map"],
        "players": info["players"],
        "event_chips": _event_chips(request, event),
        "back_url": reverse("league:agents") + _qs(event=event.pk if event else None),
    }
    return render(request, "league/agent_detail.html", context)


# ---------------------------------------------------------------- matches / teams / players

def build_row(player_id, ign, agents, acs, kills, deaths, assists, fk, fd):
    """One table row. `agents` is a list of agent names (one per map played)."""
    kills = kills or 0
    deaths = deaths or 0
    kd = round(kills / deaths, 2) if deaths else float(kills)
    return {
        "player_id": player_id,
        "ign": ign,
        "agents": [{"name": a, "icon": agent_icon(a)} for a in agents],
        "acs": acs,
        "kills": kills,
        "deaths": deaths,
        "assists": assists or 0,
        "pm": kills - deaths,
        "kd": kd,
        "fk": fk,
        "fd": fd,
    }


def match_detail(request, pk):
    match = get_object_or_404(Match.objects.select_related("team1", "team2"), pk=pk)
    maps = list(match.maps.all())

    # Which tab is selected? ?map=2 shows map 2; anything else shows all maps
    selected = None
    raw = request.GET.get("map")
    if raw and raw.isdigit():
        selected = next((m for m in maps if m.map_number == int(raw)), None)

    context = {
        "match": match,
        "maps": maps,
        "selected": selected,
    }

    if selected:
        # One map: each team's players sorted by kills
        rows1, rows2 = [], []
        for s in selected.player_stats.select_related("player").order_by("-kills"):
            row = build_row(
                s.player_id, s.player.ign, [s.agent], s.acs,
                s.kills, s.deaths, s.assists,
                s.first_kills, s.first_deaths,
            )
            if s.team_id == match.team1_id:
                rows1.append(row)
            else:
                rows2.append(row)
        context["rows1"] = rows1
        context["rows2"] = rows2
    else:
        # Agents each player used in this series, in map order, no repeats
        agents_by_player = {}
        played = (
            PlayerMapStat.objects.filter(map_result__match=match)
            .order_by("map_result__map_number")
            .values_list("player_id", "agent")
        )
        for player_id, agent in played:
            lst = agents_by_player.setdefault(player_id, [])
            if agent not in lst:
                lst.append(agent)

        # All maps: one row per player, summed across every map in the match
        totals = (
            PlayerMapStat.objects.filter(map_result__match=match)
            .values("player", "player__ign", "team")
            .annotate(
                avg_acs=Avg("acs"),
                total_kills=Sum("kills"),
                total_deaths=Sum("deaths"),
                total_assists=Sum("assists"),
                total_fk=Sum("first_kills"),
                total_fd=Sum("first_deaths"),
            )
            .order_by("-total_kills")
        )
        rows1, rows2 = [], []
        for t in totals:
            row = build_row(
                t["player"], t["player__ign"], agents_by_player.get(t["player"], []), t["avg_acs"],
                t["total_kills"], t["total_deaths"], t["total_assists"],
                t["total_fk"], t["total_fd"],
            )
            (rows1 if t["team"] == match.team1_id else rows2).append(row)
        context["rows1"] = rows1
        context["rows2"] = rows2

    return render(request, "league/match_detail.html", context)


def team_detail(request, pk):
    team = get_object_or_404(Team.objects.select_related("event"), pk=pk)

    all_matches = Match.objects.filter(Q(team1=team) | Q(team2=team)).select_related("team1", "team2")
    upcoming = all_matches.filter(status__in=["upcoming", "live"]).order_by("date")
    results = all_matches.filter(status="finished")  # newest first (Match.Meta ordering)

    # Series record: ties count as neither a win nor a loss
    wins = losses = 0
    for m in results:
        mine, theirs = (m.team1_score, m.team2_score) if m.team1_id == team.id else (m.team2_score, m.team1_score)
        if mine > theirs:
            wins += 1
        elif mine < theirs:
            losses += 1

    # Each rostered player's stats for this team
    stats = {
        s["player"]: s
        for s in PlayerMapStat.objects.filter(team=team)
        .values("player")
        .annotate(
            maps=Count("id"),
            avg_acs=Avg("acs"),
            total_kills=Sum("kills"),
            total_deaths=Sum("deaths"),
        )
    }
    roster = []
    for spot in team.roster.select_related("player").order_by("player__ign"):
        s = stats.get(spot.player_id)
        kills = s["total_kills"] if s else 0
        deaths = s["total_deaths"] if s else 0
        roster.append({
            "player_id": spot.player_id,
            "ign": spot.player.ign,
            "role": spot.player.get_role_display(),
            "maps": s["maps"] if s else 0,
            "acs": s["avg_acs"] if s else None,
            "kd": round(kills / deaths, 2) if deaths else (float(kills) if s else None),
            "pm": (kills - deaths) if s else None,
        })

    context = {
        "team": team,
        "roster": roster,
        "upcoming": upcoming,
        "results": results,
        "wins": wins,
        "losses": losses,
    }
    return render(request, "league/team_detail.html", context)


def player_detail(request, pk):
    player = get_object_or_404(Player, pk=pk)
    stats = PlayerMapStat.objects.filter(player=player)

    # Career totals across every event
    agg = stats.aggregate(
        maps=Count("id"),
        avg_acs=Avg("acs"),
        total_kills=Sum("kills"),
        total_deaths=Sum("deaths"),
        total_assists=Sum("assists"),
        total_fk=Sum("first_kills"),
        total_fd=Sum("first_deaths"),
    )
    kills = agg["total_kills"] or 0
    deaths = agg["total_deaths"] or 0
    career = {
        "maps": agg["maps"],
        "acs": agg["avg_acs"],
        "kills": kills,
        "deaths": deaths,
        "assists": agg["total_assists"] or 0,
        "kd": round(kills / deaths, 2) if deaths else float(kills),
        "pm": kills - deaths,
        "fk": agg["total_fk"],
        "fd": agg["total_fd"],
    }

    # Per-agent breakdown, most played first
    agent_rows = []
    by_agent = (
        stats.values("agent")
        .annotate(
            maps=Count("id"),
            avg_acs=Avg("acs"),
            total_kills=Sum("kills"),
            total_deaths=Sum("deaths"),
        )
        .order_by("-maps", "agent")
    )
    for a in by_agent:
        k, d = a["total_kills"] or 0, a["total_deaths"] or 0
        agent_rows.append({
            "name": a["agent"],
            "icon": agent_icon(a["agent"]),
            "maps": a["maps"],
            "acs": a["avg_acs"],
            "kd": round(k / d, 2) if d else float(k),
            "pm": k - d,
        })

    # Last 10 maps
    recent = []
    recent_stats = (
        stats.select_related("map_result__match__team1", "map_result__match__team2")
        .order_by("-map_result__match__date", "-map_result__map_number")[:10]
    )
    for s in recent_stats:
        mr = s.map_result
        match = mr.match
        if s.team_id == match.team1_id:
            mine, theirs, opponent = mr.team1_rounds, mr.team2_rounds, match.team2
        else:
            mine, theirs, opponent = mr.team2_rounds, mr.team1_rounds, match.team1
        recent.append({
            "match_id": match.id,
            "map_number": mr.map_number,
            "map_name": mr.map_name,
            "date": match.date,
            "opponent": opponent.name,
            "agent": s.agent,
            "icon": agent_icon(s.agent),
            "mine": mine,
            "theirs": theirs,
            "result": "win" if mine > theirs else ("loss" if mine < theirs else ""),
            "kills": s.kills,
            "deaths": s.deaths,
            "assists": s.assists,
            "pm": s.kills - s.deaths,
        })

    context = {
        "player": player,
        "spots": player.roster_spots.select_related("team__event"),
        "career": career,
        "agent_rows": agent_rows,
        "recent": recent,
    }
    return render(request, "league/player_detail.html", context)
