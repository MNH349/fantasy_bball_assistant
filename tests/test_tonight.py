import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fba import tonight  # noqa: E402

PACE = {"AAA": 100.0, "BBB": 104.0}


def _row(**kw):
    return {"name": "P", "nba_id": 1, "pro_team": "AAA", "value_fpg": 30.0, "minutes": 30.0,
            "positions": "PG,SG,G,UT", "injury": "ACTIVE", **kw}


def test_no_game_or_out_projects_zero():
    assert tonight.project(_row(), None, 0.0, PACE) == 0.0
    assert tonight.project(_row(injury="OUT"), "BBB", 0.0, PACE) == 0.0


def test_minutes_and_pace_adjustments():
    # 30 FP/G over 30 min; +3 inherited minutes = 33; game pace (100+104)/2 vs own 100.
    assert tonight.project(_row(), "BBB", 3.0, PACE) == round(33.0 * 1.02, 1)


def test_day_to_day_is_discounted():
    assert tonight.project(_row(injury="DAY_TO_DAY"), "AAA", 0.0, PACE) == 30.0 * tonight.DTD_FACTOR


def test_inherited_minutes_go_to_same_position_and_are_capped():
    logs = [{"player_id": 9, "team": "AAA", "game_id": f"g{i}", "game_date": f"2026-11-0{i}", "line": {}}
            for i in range(1, 6)]   # the injured starter played all 5 recent games
    rows = [
        {"name": "Hurt", "nba_id": 9, "pro_team": "AAA", "minutes": 34.0, "positions": "PG,G,UT", "injury": "OUT"},
        {"name": "Backup", "nba_id": 2, "pro_team": "AAA", "minutes": 20.0, "positions": "PG,SG,G,UT", "injury": "ACTIVE"},
        {"name": "Big", "nba_id": 3, "pro_team": "AAA", "minutes": 30.0, "positions": "C,UT", "injury": "ACTIVE"},
    ]
    extra = tonight.inherited_minutes(rows, logs)
    assert extra == {"Backup": tonight.MAX_EXTRA_MINUTES}   # half of 34 = 17 freed, capped; the C gets none


def test_only_half_of_the_minutes_move():
    logs = [{"player_id": 9, "team": "AAA", "game_id": f"g{i}", "game_date": f"2026-11-0{i}", "line": {}}
            for i in range(1, 6)]
    rows = [
        {"name": "Hurt", "nba_id": 9, "pro_team": "AAA", "minutes": 16.0, "positions": "PG,G,UT", "injury": "OUT"},
        {"name": "Backup", "nba_id": 2, "pro_team": "AAA", "minutes": 20.0, "positions": "PG,G,UT", "injury": "ACTIVE"},
    ]
    assert tonight.inherited_minutes(rows, logs) == {"Backup": 8.0}  # 16 x 0.5, under the cap


NOW = __import__("datetime").datetime(2026, 12, 1, 20, tzinfo=__import__("datetime").timezone.utc)
TEAM = [
    {"name": "Nickeil Alexander-Walker", "pro_team": "ATL", "nba_id": 9, "minutes": 30.0,
     "positions": "PG,SG,G,UT", "injury": "DAY_TO_DAY"},
    {"name": "Aaron Wiggins", "pro_team": "ATL", "nba_id": 2, "minutes": 20.0, "positions": "SG,SF,UT", "injury": "ACTIVE"},
    {"name": "Jalen Johnson", "pro_team": "ATL", "nba_id": 3, "minutes": 34.0, "positions": "SF,PF,UT", "injury": "ACTIVE"},
]


def _item(headline, story, published="2026-12-01T18:09:40Z"):
    return {"headline": headline, "story": story, "published": published}


def test_news_names_who_picks_up_minutes():
    news = {"Nickeil Alexander-Walker": [_item(
        "Alexander-Walker is questionable for Tuesday's game due to an illness.",
        "His potential absence could lead to expanded opportunities for Aaron Wiggins. "
        "He finished second on the team behind Jalen Johnson.")]}
    found = tonight.news_beneficiaries(TEAM, news, NOW)
    assert list(found) == ["Aaron Wiggins"]          # Johnson's mention has no opportunity cue


def test_return_news_and_stale_news_are_ignored():
    back = {"Nickeil Alexander-Walker": [_item("Alexander-Walker will play Tuesday.",
                                               "That means fewer minutes for Aaron Wiggins.")]}
    stale = {"Nickeil Alexander-Walker": [_item("Alexander-Walker is out.",
                                                "More minutes for Aaron Wiggins.", "2026-11-25T18:00:00Z")]}
    assert tonight.news_beneficiaries(TEAM, back, NOW) == {}
    assert tonight.news_beneficiaries(TEAM, stale, NOW) == {}


def test_questionable_player_frees_minutes_only_to_named_teammates():
    logs = [{"player_id": 9, "team": "ATL", "game_id": f"g{i}", "game_date": f"2026-11-2{i}", "line": {}}
            for i in range(1, 6)]
    assert tonight.inherited_minutes(TEAM, logs) == {}     # questionable, nobody named: nothing moves
    named = {"Aaron Wiggins": {"injured": "Nickeil Alexander-Walker", "headline": "..."}}
    # 30 min x 0.5 share x 25% chance he sits = 3.75 minutes, all to the named teammate.
    assert tonight.inherited_minutes(TEAM, logs, named) == {"Aaron Wiggins": 3.8}
