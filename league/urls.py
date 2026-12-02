from django.urls import path
from . import views

app_name = "league"

urlpatterns = [
    path("", views.home, name="home"),
    path("events/", views.events_list, name="events_list"),
    path("event/<int:pk>/", views.event_detail, name="event_detail"),
    path("agents/", views.agents_overview, name="agents"),
    path("agents/<slug:slug>/", views.agent_detail, name="agent_detail"),
    path("match/<int:pk>/", views.match_detail, name="match_detail"),
    path("team/<int:pk>/", views.team_detail, name="team_detail"),
    path("player/<int:pk>/", views.player_detail, name="player_detail"),
]
