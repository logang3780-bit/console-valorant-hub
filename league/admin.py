from django.contrib import admin, messages
from django.utils import timezone

from .models import (
    Bracket, BracketSeed, Event, MapResult, Match, Player, PlayerMapStat, RosterSpot, Team,
)


# ---------------------------------------------------------------- events and brackets

class BracketInline(admin.TabularInline):
    model = Bracket
    extra = 1
    show_change_link = True  # click through to add seeds


@admin.register(Event)
class EventAdmin(admin.ModelAdmin):
    list_display = ("name", "organizer", "status", "start_date")
    inlines = [BracketInline]


class BracketSeedInline(admin.TabularInline):
    model = BracketSeed
    extra = 8

    def get_formset(self, request, obj=None, **kwargs):
        self._bracket = obj
        return super().get_formset(request, obj, **kwargs)

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        # Only offer teams from this bracket's event
        bracket = getattr(self, "_bracket", None)
        if db_field.name == "team" and bracket is not None:
            kwargs["queryset"] = Team.objects.filter(event=bracket.event)
        return super().formfield_for_foreignkey(db_field, request, **kwargs)


def seed_order(n):
    """Seeds in bracket order, top to bottom. For 8: 1, 8, 4, 5, 2, 7, 3, 6 (1v8, 4v5, 2v7, 3v6)."""
    seeds = [1]
    while len(seeds) < n:
        total = len(seeds) * 2 + 1
        seeds = [x for s in seeds for x in (s, total - s)]
    return seeds


def round_name(n):
    return {2: "Final", 4: "Semifinals", 8: "Quarterfinals"}.get(n, f"Round of {n}")


@admin.action(description="Create first-round matches from seeds (needs 2, 4, 8 or 16 seeds)")
def create_round_one(modeladmin, request, queryset):
    for bracket in queryset:
        if bracket.format == "round_robin":
            messages.error(request, f"{bracket}: round robin brackets don't use a seeded first round.")
            continue
        if bracket.matches.exists():
            messages.error(request, f"{bracket}: it already has matches, so nothing was created.")
            continue
        seeds = list(bracket.seeds.select_related("team").order_by("seed"))
        n = len(seeds)
        if n < 2 or n & (n - 1):
            messages.error(request, f"{bracket}: needs 2, 4, 8 or 16 seeded teams (it has {n}).")
            continue

        team_at = {rank: s.team for rank, s in enumerate(seeds, start=1)}
        order = seed_order(n)
        side = "upper" if bracket.format == "double" else ""
        for slot, (a, b) in enumerate(zip(order[0::2], order[1::2]), start=1):
            Match.objects.create(
                event=bracket.event, bracket=bracket, team1=team_at[a], team2=team_at[b],
                date=timezone.now(), status="upcoming",
                side=side, round_label=round_name(n), round_order=1, slot=slot,
            )
        messages.success(
            request,
            f"{bracket}: created {n // 2} first-round matches. Open Matches to set their dates.",
        )


@admin.register(Bracket)
class BracketAdmin(admin.ModelAdmin):
    list_display = ("name", "event", "format", "order")
    list_filter = ("event",)
    inlines = [BracketSeedInline]
    actions = [create_round_one]


# ---------------------------------------------------------------- teams and players

class RosterInline(admin.TabularInline):
    model = RosterSpot
    extra = 5


@admin.register(Team)
class TeamAdmin(admin.ModelAdmin):
    list_display = ("name", "event")
    list_filter = ("event",)
    inlines = [RosterInline]


admin.site.register(Player)


# ---------------------------------------------------------------- matches and stats

class PlayerMapStatInline(admin.TabularInline):
    model = PlayerMapStat
    extra = 10  # 5 players per team


@admin.register(MapResult)
class MapResultAdmin(admin.ModelAdmin):
    inlines = [PlayerMapStatInline]


class MapResultInline(admin.TabularInline):
    model = MapResult
    extra = 3
    max_num = 3  # change to 5 for best-of-5


@admin.register(Match)
class MatchAdmin(admin.ModelAdmin):
    list_display = ("__str__", "event", "bracket", "side", "round_label", "status")
    list_filter = ("event", "bracket", "status")
    inlines = [MapResultInline]
    fieldsets = [
        (None, {"fields": ["event", "team1", "team2", "date", "status", "team1_score", "team2_score"]}),
        ("Bracket placement (optional)", {
            "fields": ["bracket", "side", "round_label", "round_order", "slot"],
            "description": "Pick the bracket, then say where this match sits in it.",
        }),
    ]
