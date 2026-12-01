"""Thin wrapper around the espn_api basketball League.

Isolates every ESPN-specific detail (auth, object shapes) behind a few helpers
so the rest of the codebase deals in plain dicts.
"""
from __future__ import annotations

from typing import Any

from config import Config
from fba import scoring


ESPN_FBA_BASE = "https://lm-api-reads.fantasy.espn.com/apis/v3/games/fba"


def get_league(cfg: Config):
    """Return a connected espn_api basketball League for the configured season."""
    from espn_api.basketball import League  # imported lazily so tests don't need the dep

    return League(
        league_id=cfg.league_id,
        year=cfg.season,
        espn_s2=cfg.espn_s2,
        swid=cfg.swid,
    )


def fetch_scoring_formula(cfg: Config) -> dict[str, float]:
    """Read the league's real per-stat Points formula from ESPN's raw settings.

    The espn_api Settings object doesn't expose per-stat point values, so we hit
    the mSettings view directly and map ESPN statIds to canonical keys. Falls
    back to DEFAULT_SCORING on any failure.
    """
    import requests

    url = f"{ESPN_FBA_BASE}/seasons/{cfg.season}/segments/0/leagues/{cfg.league_id}"
    try:
        resp = requests.get(
            url,
            params={"view": "mSettings"},
            cookies={"espn_s2": cfg.espn_s2, "SWID": cfg.swid},
            timeout=30,
        )
        resp.raise_for_status()
        items = resp.json()["settings"]["scoringSettings"]["scoringItems"]
    except (requests.RequestException, KeyError, ValueError) as exc:  # noqa: BLE001
        print(f"[scoring] could not read league formula ({exc}); using DEFAULT_SCORING.")
        return dict(scoring.DEFAULT_SCORING)

    formula: dict[str, float] = {}
    for item in items:
        key = scoring.ESPN_STAT_ID_TO_KEY.get(item.get("statId"))
        if key:
            formula[key] = float(item.get("points", 0.0))
    return formula or dict(scoring.DEFAULT_SCORING)


def fetch_current_teams(cfg: Config, pool_size: int = 800) -> dict[str, str]:
    """Map player name -> current pro team abbreviation for the 26-27 season.

    Combines every fantasy roster with the free-agent pool so it works before
    or after the draft. ESPN uses ASCII names, which match DARKO's spellings.
    """
    league = get_league(cfg)
    teams: dict[str, str] = {}
    for team in league.teams:
        for p in getattr(team, "roster", []) or []:
            if p.name:
                teams[p.name] = getattr(p, "proTeam", None)
    for p in league.free_agents(size=pool_size):
        if p.name and p.name not in teams:
            teams[p.name] = getattr(p, "proTeam", None)
    return teams


def fetch_espn_player_data(cfg: Config, pool_size: int = 800) -> dict[str, dict]:
    """One pass over the league: {name: {team, espn_proj_total, espn_proj_avg, injury}}.

    Combines what `fetch_current_teams` and `fetch_espn_projections` each fetched
    separately, so the board only builds/reads the league once instead of twice.
    """
    league = get_league(cfg)
    out: dict[str, dict] = {}

    def record(p):
        if not p.name or p.name in out:
            return
        out[p.name] = {
            "team": getattr(p, "proTeam", None),
            "espn_proj_total": getattr(p, "projected_total_points", 0.0) or 0.0,
            "espn_proj_avg": getattr(p, "projected_avg_points", 0.0) or 0.0,
            "injury": getattr(p, "injuryStatus", None),
        }

    for team in league.teams:
        for p in getattr(team, "roster", []) or []:
            record(p)
    for p in league.free_agents(size=pool_size):
        record(p)
    return out


def _waiver_dates(league) -> dict[str, str]:
    """{player name: ISO date he clears waivers} for players on waivers now."""
    import json
    from datetime import datetime

    filters = {"players": {"filterStatus": {"value": ["WAIVERS"]}, "filterSlotIds": {"value": []},
                           "limit": 200, "sortPercOwned": {"sortPriority": 1, "sortAsc": False}}}
    data = league.espn_request.league_get(
        params={"view": "kona_player_info", "scoringPeriodId": league.current_week},
        headers={"x-fantasy-filter": json.dumps(filters)},
    )
    return {
        p["player"]["fullName"]: datetime.fromtimestamp(p["waiverProcessDate"] / 1000).date().isoformat()
        for p in data.get("players", []) if p.get("waiverProcessDate")
    }


def _adds_since(league, team_name: str, since_iso: str) -> int:
    """How many players `team_name` has added (FA or waiver) since `since_iso`."""
    from datetime import datetime

    adds, offset = 0, 0
    while True:
        page = league.recent_activity(size=25, offset=offset)
        for act in page:
            if datetime.fromtimestamp(act.date / 1000).date().isoformat() < since_iso:
                return adds
            adds += sum(1 for team, action, *_ in act.actions
                        if team and team.team_name == team_name and action in ("FA ADDED", "WAIVER ADDED"))
        if len(page) < 25:
            return adds
        offset += 25


def fetch_roster_status(cfg: Config, period_start: str, pool_size: int = 800) -> dict:
    """Who owns whom right now, plus what the planner needs about my team.

    Returns {by_name, my_team_name, adds_used}. For each player: `rostered_by`
    (fantasy team, None for a free agent), `is_mine`, `injury`, `positions`
    (ESPN lineup slots he can fill, e.g. "PG,SG,G,UT"), `lineup_slot` (where
    his owner has him, "IR" included), `espn_avg` (ESPN's season-to-date FP/G,
    what other managers see) over `espn_games`, `espn_proj_avg` (ESPN's
    projection), and
    `waiver_until` (ISO date he can be added, if he's on waivers).
    `adds_used` counts my adds since `period_start` (the matchup's Monday).
    """
    league = get_league(cfg)
    mine = my_team(league, cfg)
    my_name = getattr(mine, "team_name", None)
    waivers = _waiver_dates(league)

    def injury_of(p):
        inj = getattr(p, "injuryStatus", None)
        return inj if isinstance(inj, str) else None  # FA objects return [] here

    def payload(p, rostered_by):
        slots = [s for s in (getattr(p, "eligibleSlots", None) or []) if s not in ("BE", "IR")]
        avg, total = getattr(p, "avg_points", 0.0) or 0.0, getattr(p, "total_points", 0.0) or 0.0
        return {
            "rostered_by": rostered_by,
            "is_mine": rostered_by == my_name,
            "injury": injury_of(p),
            "positions": ",".join(slots),
            "lineup_slot": getattr(p, "lineupSlot", None) if rostered_by else None,
            "espn_avg": avg,
            "espn_games": round(total / avg) if avg else 0,
            "espn_proj_avg": getattr(p, "projected_avg_points", 0.0) or 0.0,
            "pro_team": getattr(p, "proTeam", None),
            "waiver_until": None if rostered_by else waivers.get(p.name),
            "espn_id": getattr(p, "playerId", None),
        }

    by_name: dict[str, dict] = {}
    for team in league.teams:
        for p in getattr(team, "roster", []) or []:
            if p.name:
                by_name[p.name] = payload(p, team.team_name)
    for p in league.free_agents(size=pool_size):
        if p.name and p.name not in by_name:
            by_name[p.name] = payload(p, None)
    return {
        "by_name": by_name,
        "my_team_name": my_name,
        "adds_used": _adds_since(league, my_name, period_start) if my_name else 0,
    }


def fetch_player_news(cfg: Config, espn_ids: list[int]) -> dict[str, list[dict]]:
    """{player name: ESPN news items [{published, headline, story}]}, newest first.

    One request per player, so pass only the players whose news matters (the
    injured and questionable rotation players).
    """
    if not espn_ids:
        return {}
    players = get_league(cfg).player_info(playerId=list(espn_ids), include_news=True)
    players = players if isinstance(players, list) else [players] if players else []
    return {p.name: sorted(p.news or [], key=lambda n: n.get("published", ""), reverse=True) for p in players}


def fetch_espn_projections(cfg: Config, pool_size: int = 800) -> dict[str, dict]:
    """Map player name -> ESPN's own projection, as a consensus cross-reference.

    Returns {name: {espn_proj_total, espn_proj_avg, injury}} for every rostered
    and free-agent player. ESPN's projections run optimistic (generous minutes),
    so they're a sanity check, not a target — big divergences flag value or risk.
    """
    league = get_league(cfg)
    out: dict[str, dict] = {}

    def record(p):
        if not p.name or p.name in out:
            return
        out[p.name] = {
            "espn_proj_total": getattr(p, "projected_total_points", 0.0) or 0.0,
            "espn_proj_avg": getattr(p, "projected_avg_points", 0.0) or 0.0,
            "team": getattr(p, "proTeam", None),
            "injury": getattr(p, "injuryStatus", None),
        }

    for team in league.teams:
        for p in getattr(team, "roster", []) or []:
            record(p)
    for p in league.free_agents(size=pool_size):
        record(p)
    return out


def player_stat_line(player) -> dict[str, float]:
    """Extract a per-game canonical stat line from an espn_api Player.

    espn_api stores stats in `player.stats`, keyed by scoring period, each with
    'avg'/'total' breakdown dicts. Structure varies by library version, so we
    probe defensively and return what we can (missing keys -> handled downstream).
    NOTE: confirm the exact shape against live data in diagnostics before trusting.
    """
    stats: dict[str, Any] = getattr(player, "stats", {}) or {}
    # Prefer the season aggregate (period '0' or the '00YYYY' total key).
    season_block = None
    for key, block in stats.items():
        if str(key) in ("0", "0000") or "avg" in (block or {}):
            season_block = block
            break
    if season_block is None and stats:
        season_block = next(iter(stats.values()))

    avg = (season_block or {}).get("avg", {}) if season_block else {}
    # ESPN uses its own abbreviations; map the ones we care about.
    src_to_key = {
        "PTS": "PTS", "REB": "REB", "AST": "AST", "STL": "STL", "BLK": "BLK",
        "TO": "TO", "FGM": "FGM", "FGA": "FGA", "FTM": "FTM", "FTA": "FTA",
        "3PTM": "3PM", "3PM": "3PM", "3PTA": "3PA", "3PA": "3PA",
    }
    return {dst: float(avg.get(src, 0.0)) for src, dst in src_to_key.items() if src in avg}


def my_team(league, cfg: Config):
    """Best-effort lookup of the user's own team (by SWID owner match)."""
    for team in league.teams:
        owners = getattr(team, "owners", []) or []
        owner_ids = [o.get("id") if isinstance(o, dict) else o for o in owners]
        if cfg.swid and cfg.swid in owner_ids:
            return team
    return None


def league_snapshot(league, cfg: Config, scoring_formula: dict[str, float]) -> dict:
    """Compact, print-friendly summary of the league's current state."""
    teams = [
        {"name": t.team_name, "wins": t.wins, "losses": t.losses}
        for t in league.teams
    ]
    mine = my_team(league, cfg)
    roster = []
    if mine is not None:
        for p in mine.roster:
            line = player_stat_line(p)
            roster.append(
                {
                    "name": p.name,
                    "positions": getattr(p, "eligibleSlots", None) or getattr(p, "position", ""),
                    "proTeam": getattr(p, "proTeam", ""),
                    "fpts_pg": scoring.fantasy_points(line, scoring_formula),
                }
            )
        roster.sort(key=lambda r: r["fpts_pg"], reverse=True)
    return {"teams": teams, "my_team": getattr(mine, "team_name", None), "roster": roster}


def free_agent_pool(league, scoring_formula: dict[str, float], size: int = 50) -> list[dict]:
    """Ranked free-agent pool by per-game fantasy points."""
    fas = league.free_agents(size=size)
    rows = []
    for p in fas:
        line = player_stat_line(p)
        rows.append(
            {
                "name": p.name,
                "positions": getattr(p, "eligibleSlots", None) or getattr(p, "position", ""),
                "proTeam": getattr(p, "proTeam", ""),
                "fpts_pg": scoring.fantasy_points(line, scoring_formula),
            }
        )
    rows.sort(key=lambda r: r["fpts_pg"], reverse=True)
    return rows
