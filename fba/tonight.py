"""Single-game projection: what a player should score on one specific night.

Season FP/G treats every night alike, but a role player's big nights are fairly
predictable. Two adjustments on top of the blended FP/G:
  1. Teammates out — half of an injured rotation player's minutes flow to
     healthy teammates: the ones his latest ESPN news names, if any, otherwise
     his position group, in proportion to their own minutes. Scaled by how much
     he'd still been playing, so a long-term absence that's already in
     everyone's recent numbers isn't counted twice.
  2. Opponent pace — a faster game means more possessions and more stats.
A player whose team doesn't play, or who is OUT, projects to zero. Today's
injury list is assumed to hold for the rest of the week; the daily refresh
corrects it.

Backtested on 1,540 player-games (10/28-11/11), each rebuilt from that morning's
data: half-strength injury minutes beat both none and full strength (full
over-projected by ~1.8 FP); pace helped slightly. A last-5-game form blend made
things worse at every weight, since the base FP/G already leans on recent games
(K=5), so it was dropped. Day-to-day players suited up 75% of the time.
"""
from __future__ import annotations

import re
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Mapping

from fba import names

RECENT_GAMES = 5          # window for judging how much an injured player had been playing
ROTATION_MINUTES = 15.0   # injured players below this free up no meaningful minutes
INJURY_MINUTES_SHARE = 0.5  # share of his minutes that go to same-position teammates
MAX_EXTRA_MINUTES = 8.0   # cap on minutes one player can inherit
DTD_FACTOR = 0.75         # day-to-day: share of the time they actually played
INACTIVE = {"OUT", "SUSPENSION", "INJURY_RESERVE"}
NEWS_HOURS = 48           # older ESPN news no longer points minutes anywhere
# Words in an ESPN news sentence that mean a named teammate picks up minutes.
OPPORTUNITY_CUES = ("opportunit", "minutes", "role", "start", "step", "absence", "fill",
                    "uptick", "expanded", "increase", "more run", "could see", "benefit")
# A latest headline like this means he's coming back, so nobody gains minutes.
RETURN_CUES = ("cleared", "will play", "is available", "will return", "back in the lineup",
               "upgraded to probable", "active for", "expected to play", "set to return")
POSITION_GROUP = {"PG": "guard", "SG": "guard", "SF": "wing", "PF": "big", "C": "big"}


def position_groups(positions: str | None) -> list[str]:
    """Position groups a player covers, primary first (from ESPN's slot list)."""
    groups = [POSITION_GROUP[p] for p in (positions or "").split(",") if p in POSITION_GROUP]
    return list(dict.fromkeys(groups))


def _recent_share(logs: list[dict], n: int = RECENT_GAMES) -> dict[int, float]:
    """{nba_id: fraction of his team's last `n` games he appeared in}."""
    team_games = defaultdict(dict)
    for g in logs:
        team_games[g["team"]][g["game_id"]] = g["game_date"]
    last_games = {t: set(sorted(gs, key=gs.get)[-n:]) for t, gs in team_games.items()}
    appeared = defaultdict(set)
    for g in logs:
        if g["game_id"] in last_games.get(g["team"], ()):
            appeared[g["player_id"]].add(g["game_id"])
    return {pid: len(ids) / n for pid, ids in appeared.items()}


def news_beneficiaries(rows: list[dict], news: Mapping[str, list[dict]],
                       now: datetime | None = None) -> dict[str, dict]:
    """{teammate: {injured, headline}} for teammates an injured player's recent
    ESPN news names as picking up his minutes ("could lead to expanded
    opportunities for Aaron Wiggins and Kingston Flemings").

    Reads only each player's latest news item from the last 48 hours, and skips
    it if it says he's coming back ("cleared", "will play"). Only sentences with
    an opportunity cue count, so a teammate mentioned for some other reason
    ("second on the team behind Jalen Johnson") isn't boosted.
    """
    now = now or datetime.now(timezone.utc)
    by_team = defaultdict(list)
    for r in rows:
        by_team[r.get("pro_team")].append(r)
    team_of = {r["name"]: r.get("pro_team") for r in rows}

    found: dict[str, dict] = {}
    for injured, items in news.items():
        if not items:
            continue
        latest = max(items, key=lambda n: n.get("published", ""))
        published = datetime.fromisoformat(latest["published"].replace("Z", "+00:00"))
        if now - published > timedelta(hours=NEWS_HOURS):
            continue
        if any(cue in latest["headline"].lower() for cue in RETURN_CUES):
            continue
        mates = [m for m in by_team.get(team_of.get(injured), []) if m["name"] != injured]
        for sentence in re.split(r"(?<=[.!?])\s+", f"{latest['headline']} {latest['story']}"):
            if not any(cue in sentence.lower() for cue in OPPORTUNITY_CUES):
                continue
            padded = f" {names.normalize(sentence)} "
            for m in mates:
                if m["name"] not in found and f" {names.normalize(m['name'])} " in padded:
                    found[m["name"]] = {"injured": injured, "headline": latest["headline"]}
    return found


def inherited_minutes(rows: list[dict], logs: list[dict],
                      beneficiaries: Mapping[str, dict] | None = None) -> dict[str, float]:
    """{player name: extra minutes} from injured rotation teammates.

    Half of an absent player's minutes move (scaled by how much he'd still been
    playing). If ESPN news names who picks them up, they go to those teammates;
    otherwise they spread across his position group. A questionable player frees
    minutes only through named teammates, weighted by the chance he sits.
    """
    beneficiaries = beneficiaries or {}
    named = defaultdict(list)
    for mate, info in beneficiaries.items():
        named[info["injured"]].append(mate)
    healthy = {r["name"]: r for r in rows if r.get("injury") not in INACTIVE and (r.get("minutes") or 0) > 0}
    share = _recent_share(logs)

    pots = defaultdict(float)            # (team, group) -> minutes freed up
    named_pots: list[tuple[float, list[dict]]] = []
    for r in rows:
        groups = position_groups(r.get("positions"))
        if (r.get("minutes") or 0) < ROTATION_MINUTES or not groups:
            continue
        takers = [healthy[m] for m in named.get(r["name"], []) if m in healthy]
        sits = 1.0 if r.get("injury") in INACTIVE else (1 - DTD_FACTOR) if r.get("injury") == "DAY_TO_DAY" else 0.0
        if not sits or (sits < 1 and not takers):
            continue
        freed = r["minutes"] * share.get(r.get("nba_id"), 0.0) * INJURY_MINUTES_SHARE * sits
        if takers:
            named_pots.append((freed, takers))
        else:
            pots[(r.get("pro_team"), groups[0])] += freed

    for (team, group), freed in pots.items():
        named_pots.append((freed, [r for r in healthy.values() if r.get("pro_team") == team
                                   and group in position_groups(r.get("positions"))]))

    extra = defaultdict(float)
    for freed, takers in named_pots:
        total = sum(r["minutes"] for r in takers)
        for r in takers:
            extra[r["name"]] += freed * r["minutes"] / total
    return {name: round(min(m, MAX_EXTRA_MINUTES), 1) for name, m in extra.items() if m > 0}


def project(row: dict, opponent: str | None, extra_minutes: float, pace: Mapping[str, float]) -> float:
    """Projected fantasy points for one game (0 if no game or inactive)."""
    if opponent is None or row.get("injury") in INACTIVE:
        return 0.0
    base = row["value_fpg"]
    minutes = row.get("minutes") or 0
    if minutes:
        base += base / minutes * extra_minutes
    own, opp = pace.get(row.get("pro_team")), pace.get(opponent)
    if own and opp:
        base *= (own + opp) / 2 / own
    if row.get("injury") == "DAY_TO_DAY":
        base *= DTD_FACTOR
    return round(base, 1)


def nightly(rows: list[dict], days: list[str], team_games: Mapping[str, Mapping[str, str]],
            logs: list[dict], pace: Mapping[str, float],
            beneficiaries: Mapping[str, dict] | None = None) -> dict[str, dict[str, float]]:
    """{player name: {ISO date: projected FP}} for every row over `days`."""
    extra = inherited_minutes(rows, logs, beneficiaries)
    return {
        r["name"]: {
            d: project(r, team_games.get(r.get("pro_team"), {}).get(d), extra.get(r["name"], 0.0), pace)
            for d in days
        }
        for r in rows
    }
