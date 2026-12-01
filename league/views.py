import re

from django.db.models import Avg, Count, Q, Sum
from django.shortcuts import get_object_or_404, render
from django.templatetags.static import static

from .models import Event, Match, Player, PlayerMapStat, Team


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


def event_detail(request, pk):
    event = get_object_or_404(Event, pk=pk)
    matches = event.matches.select_related("team1", "team2")

    # Bracket: group matches by stage, then by round (columns, left to right)
    bracketed = list(matches.exclude(round_label="").order_by("date"))
    stage_names = []
    for m in bracketed:
        if m.stage not in stage_names:
            stage_names.append(m.stage)  # stages appear in the order of their earliest match

    stages = []
    for name in stage_names:
        rounds = {}
        for m in bracketed:
            if m.stage != name:
                continue
            r = rounds.setdefault(m.round_order, {"label": m.round_label, "matches": []})
            r["matches"].append(m)
        stages.append({
            "name": name or "Bracket",
            "rounds": [rounds[k] for k in sorted(rounds)],
        })

    tab = request.GET.get("tab")
    if tab not in ("matches", "bracket", "teams"):
        tab = "bracket" if stages else "matches"

    context = {
        "event": event,
        "tab": tab,
        "stages": stages,
        "upcoming": matches.filter(status__in=["upcoming", "live"]).order_by("date"),
        "results": matches.filter(status="finished"),
        "teams": event.teams.order_by("name"),
    }
    return render(request, "league/event_detail.html", context)


def agent_icon(agent):
    """URL of an agent's image: 'KAY/O' -> .../agents/kayo.png"""
    slug = re.sub(r"[^a-z0-9]", "", agent.lower())
    return static(f"league/agents/{slug}.png")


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