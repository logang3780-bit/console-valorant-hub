from django.contrib import admin
from .models import Event, Team, Player, RosterSpot, Match, MapResult, PlayerMapStat


class RosterInline(admin.TabularInline):
    model = RosterSpot
    extra = 5


@admin.register(Event)
class EventAdmin(admin.ModelAdmin):
    list_display = ("name", "organizer", "status", "start_date")


@admin.register(Team)
class TeamAdmin(admin.ModelAdmin):
    list_display = ("name", "event")
    list_filter = ("event",)
    inlines = [RosterInline]


class PlayerMapStatInline(admin.TabularInline):
    model = PlayerMapStat
    extra = 10


@admin.register(MapResult)
class MapResultAdmin(admin.ModelAdmin):
    inlines = [PlayerMapStatInline]


class MapResultInline(admin.TabularInline):
    model = MapResult
    extra = 3
    max_num = 3


@admin.register(Match)
class MatchAdmin(admin.ModelAdmin):
    list_display = ("__str__", "event", "stage", "round_label", "status")
    list_filter = ("event", "status", "stage")
    inlines = [MapResultInline]


admin.site.register(Player)