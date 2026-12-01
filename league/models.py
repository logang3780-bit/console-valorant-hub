from django.db import models
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError


class Event(models.Model):
    STATUS_CHOICES = [
        ("upcoming", "Upcoming"),
        ("ongoing", "Ongoing"),
        ("completed", "Completed"),
    ]

    name = models.CharField(max_length=150)
    organizer = models.CharField(max_length=100, blank=True)
    start_date = models.DateField(null=True, blank=True)
    end_date = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="upcoming")

    class Meta:
        ordering = ["-start_date"]

    def __str__(self):
        return self.name


class Team(models.Model):
    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name="teams")
    name = models.CharField(max_length=100)
    tag = models.CharField(max_length=10, blank=True)
    logo = models.ImageField(upload_to="team_logos/", blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["event", "name"], name="unique_team_name_per_event"),
        ]

    def __str__(self):
        return self.name


class Player(models.Model):
    ROLE_CHOICES = [
        ("duelist", "Duelist"),
        ("initiator", "Initiator"),
        ("controller", "Controller"),
        ("sentinel", "Sentinel"),
        ("flex", "Flex"),
    ]

    # Links the player to a login account (optional until they sign up)
    user = models.OneToOneField(User, on_delete=models.SET_NULL, null=True, blank=True)
    ign = models.CharField(max_length=50)  # in-game name
    role = models.CharField(max_length=20, choices=ROLE_CHOICES, blank=True)

    def __str__(self):
        return self.ign


class RosterSpot(models.Model):
    team = models.ForeignKey(Team, on_delete=models.CASCADE, related_name="roster")
    player = models.ForeignKey(Player, on_delete=models.PROTECT, related_name="roster_spots")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["team", "player"], name="unique_player_per_team"),
        ]

    def clean(self):
        # A player can be on only one team per event
        if self.team_id and self.player_id:
            clash = RosterSpot.objects.filter(
                player=self.player, team__event=self.team.event
            ).exclude(pk=self.pk)
            if clash.exists():
                raise ValidationError("That player is already on a team in this event.")

    def __str__(self):
        return f"{self.player} - {self.team} ({self.team.event})"


class Match(models.Model):
    STATUS_CHOICES = [
        ("upcoming", "Upcoming"),
        ("live", "Live"),
        ("finished", "Finished"),
    ]

    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name="matches")
    team1 = models.ForeignKey(Team, on_delete=models.PROTECT, related_name="home_matches")
    team2 = models.ForeignKey(Team, on_delete=models.PROTECT, related_name="away_matches")
    date = models.DateTimeField()
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="upcoming")
    team1_score = models.IntegerField(default=0)  # maps won
    team2_score = models.IntegerField(default=0)  # maps won

    # Bracket placement (all optional). Leave round_label empty for matches that aren't in a bracket.
    stage = models.CharField(max_length=50, blank=True)         # e.g. "Upper Bracket", "Lower Bracket", "Group A"
    round_label = models.CharField(max_length=50, blank=True)   # e.g. "Quarterfinals"
    round_order = models.PositiveSmallIntegerField(default=0)   # 1, 2, 3... left-to-right column order

    class Meta:
        ordering = ["-date"]  # newest matches first

    def __str__(self):
        return f"{self.team1} vs {self.team2} ({self.date:%b %d, %Y})"


class MapResult(models.Model):
    match = models.ForeignKey(Match, on_delete=models.CASCADE, related_name="maps")
    map_number = models.PositiveSmallIntegerField()  # 1, 2, or 3
    map_name = models.CharField(max_length=50)       # e.g. "Ascent"
    team1_rounds = models.PositiveSmallIntegerField(default=0)
    team2_rounds = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["map_number"]
        constraints = [
            models.UniqueConstraint(fields=["match", "map_number"], name="unique_map_number_per_match"),
        ]

    def __str__(self):
        return f"{self.match} - Map {self.map_number}: {self.map_name}"


class PlayerMapStat(models.Model):
    AGENT_CHOICES = [
        ("Astra", "Astra"), ("Breach", "Breach"), ("Brimstone", "Brimstone"),
        ("Chamber", "Chamber"), ("Clove", "Clove"), ("Cypher", "Cypher"),
        ("Deadlock", "Deadlock"), ("Fade", "Fade"), ("Gekko", "Gekko"),
        ("Harbor", "Harbor"), ("Iso", "Iso"), ("Jett", "Jett"),
        ("KAY/O", "KAY/O"), ("Killjoy", "Killjoy"), ("Neon", "Neon"),
        ("Omen", "Omen"), ("Phoenix", "Phoenix"), ("Raze", "Raze"),
        ("Reyna", "Reyna"), ("Sage", "Sage"), ("Skye", "Skye"),
        ("Sova", "Sova"), ("Tejo", "Tejo"), ("Viper", "Viper"),
        ("Vyse", "Vyse"), ("Waylay", "Waylay"), ("Yoru", "Yoru"),
    ]

    map_result = models.ForeignKey(MapResult, on_delete=models.CASCADE, related_name="player_stats")
    player = models.ForeignKey(Player, on_delete=models.PROTECT, related_name="map_stats")
    # Filled in automatically from the roster; hidden in the admin
    team = models.ForeignKey(Team, on_delete=models.PROTECT, null=True, blank=True, editable=False)
    agent = models.CharField(max_length=50, choices=AGENT_CHOICES)
    kills = models.PositiveSmallIntegerField(default=0)
    deaths = models.PositiveSmallIntegerField(default=0)
    assists = models.PositiveSmallIntegerField(default=0)
    acs = models.PositiveSmallIntegerField(null=True, blank=True)           # optional
    first_kills = models.PositiveSmallIntegerField(null=True, blank=True)   # optional
    first_deaths = models.PositiveSmallIntegerField(null=True, blank=True)  # optional

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["map_result", "player"], name="one_stat_row_per_player_per_map"),
        ]

    def _team_from_roster(self):
        """The team this player is on in this match's event, if it is one of the two teams playing."""
        match = self.map_result.match
        spot = (
            RosterSpot.objects
            .filter(player=self.player, team__event=match.event)
            .select_related("team")
            .first()
        )
        if spot and spot.team_id in (match.team1_id, match.team2_id):
            return spot.team
        return None

    def clean(self):
        if self.player_id and self.map_result_id:
            team = self._team_from_roster()
            if team is None:
                raise ValidationError(
                    f"{self.player} isn't on either team in this match. "
                    "Add them to a roster first, or check that you picked the right player."
                )
            self.team = team

    def save(self, *args, **kwargs):
        if self.team_id is None:
            self.team = self._team_from_roster()
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.player} - {self.map_result}"