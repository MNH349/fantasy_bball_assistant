"""Streamlit dashboard over the daily snapshots.

Run:  venv/bin/streamlit run dashboard.py
Reads what the 8 AM job saved (snapshot DB + the day's plan/trades file), so it
opens instantly. "Refresh now" re-runs the daily job; if this morning's run was
missed (Mac off at 8), it runs automatically the first time the page opens.
"""
from __future__ import annotations

import html
import subprocess
import sys
from datetime import date
from pathlib import Path

import altair as alt
import pandas as pd
import streamlit as st

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from config import HISTORY_DB  # noqa: E402
from fba import ranking, storage, trades  # noqa: E402

st.set_page_config(page_title="Fantasy Assistant", page_icon="🏀", layout="wide")
st.html(f"<style>{(ROOT / 'dashboard.css').read_text()}</style>")

BASE_POSITIONS = ("PG", "SG", "SF", "PF", "C")
METRICS = {"FP/G": "value_fpg", "Minutes": "minutes", "ROS value": "value_ros", "DPM": "dpm"}
GREEN, RED, AMBER_TEXT, SLATE, MAPLE = "#13784A", "#B42318", "#8A5A00", "#5B6B82", "#F1E3C6"


def run_daily_update() -> tuple[bool, str]:
    result = subprocess.run([sys.executable, str(ROOT / "scripts" / "daily_update.py")],
                            cwd=ROOT, capture_output=True, text=True)
    return result.returncode == 0, (result.stdout + result.stderr)[-2000:]


def refresh(reason: str) -> None:
    with st.spinner(f"{reason} — running the daily update (about a minute) ..."):
        ok, log = run_daily_update()
    st.cache_data.clear()
    if not ok:
        st.error("The update failed. Most often the ESPN cookies in .env have expired.")
        st.code(log)


def data_version() -> float:
    """Changes whenever the daily job writes, so cached reads refresh with it."""
    return HISTORY_DB.stat().st_mtime if HISTORY_DB.exists() else 0.0


@st.cache_data
def load(day: str | None, version: float) -> tuple[list[dict], dict]:
    return storage.load_snapshot(day), storage.load_extras(day)


@st.cache_data
def weekly(monday: str, version: float) -> tuple[dict, str | None, str | None]:
    return ranking.weekly_for(monday)


@st.cache_data
def history(name: str, version: float) -> list[dict]:
    return storage.player_history(name, days=120)


def positions(r: dict) -> str:
    return "/".join(p for p in (r.get("positions") or "").split(",") if p in BASE_POSITIONS)


def move_color(value: str) -> str:
    if value.startswith("▲"):
        return f"color: {GREEN}; font-weight: 600"
    if value.startswith("▼"):
        return f"color: {RED}; font-weight: 600"
    return f"color: {SLATE}"


def injury_color(value: str) -> str:
    if value in ("OUT", "SUSPENSION", "INJURY_RESERVE"):
        return f"color: {RED}; font-weight: 600"
    return f"color: {AMBER_TEXT}; font-weight: 600" if value == "DAY_TO_DAY" else ""


def your_rows(row: pd.Series) -> list[str]:
    return [f"background-color: {MAPLE}" if row.get("Owner") == "You" else ""] * len(row)


def column_config(frame: pd.DataFrame) -> dict:
    """Shared number formats; ROS doubles as a bar so magnitude reads at a glance."""
    ros_max = float(frame["ROS"].max()) if "ROS" in frame and len(frame) else 1.0
    return {
        "Rk": st.column_config.NumberColumn(width="small"),
        "FP/G": st.column_config.NumberColumn(format="%.1f"),
        "ESPN avg": st.column_config.NumberColumn(format="%.1f"),
        "Tonight": st.column_config.NumberColumn(format="%.0f"),
        "ΔMPG": st.column_config.NumberColumn(format="%+.1f"),
        "DPM": st.column_config.NumberColumn(format="%+.1f"),
        "Gain": st.column_config.NumberColumn(format="+%d"),
        "ROS": st.column_config.ProgressColumn(format="%d", min_value=0, max_value=ros_max, color="#13294B"),
    }


def show_table(frame: pd.DataFrame, height: int | str = "auto", empty: str = "Nobody this week.") -> None:
    if not len(frame):
        st.write(empty)
        return
    styled = frame.style
    if "Move" in frame:
        styled = styled.map(move_color, subset=["Move"])
    if "Injury" in frame:
        styled = styled.map(injury_color, subset=["Injury"])
    if "Owner" in frame:
        styled = styled.apply(your_rows, axis=1)
    st.dataframe(styled, hide_index=True, width="stretch", height=height, column_config=column_config(frame))


def short_day(iso: str) -> str:
    return date.fromisoformat(iso).strftime("%a %m/%d")


def long_day(iso: str) -> str:
    d = date.fromisoformat(iso)
    return f"{d:%A, %B} {d.day}"


def matchup_span(period: list[str]) -> str:
    """'November 9–15', or 'November 30 – December 6' across months."""
    a, b = (date.fromisoformat(d) for d in period)
    return f"{a:%B} {a.day}–{b.day}" if a.month == b.month else f"{a:%B} {a.day} – {b:%B} {b.day}"


def scoreboard(plan: dict, today: str) -> str:
    adds_left = 7 - plan["adds_used"]
    planned = len(plan["moves"])
    gain = plan["points_after"] - plan["points_before"]
    cells = [
        (f"{adds_left}<small>of 7</small>", "Adds left this matchup",
         f"{planned} planned this week" if planned else ""),
        (f"{plan['open_slots_after'].get(today, 0)}", "Open starting slots tonight", ""),
        (f"{plan['points_after']:.0f}", "Projected lineup points through Sunday",
         f"{gain:+.0f} from this week's plan" if round(gain) else ""),
    ]
    body = "".join(
        f'<div class="cell"><div class="value">{v}</div><div class="label">{label}</div>'
        + (f'<div class="note">{note}</div>' if note else "") + "</div>"
        for v, label, note in cells)
    return f'<div class="scoreboard">{body}</div>'


def move_card(title: str, detail: str, kind: str = "") -> str:
    return (f'<div class="move {kind}"><strong>{html.escape(title)}</strong>'
            f"<span>{html.escape(detail)}</span></div>")


# --- Header + refresh -------------------------------------------------------
today = date.today().isoformat()
if storage.latest_date() != today and not st.session_state.get("auto_refreshed"):
    st.session_state["auto_refreshed"] = True
    refresh("This morning's run was missed")

rows, extras = load(storage.latest_date(), data_version())
left, right = st.columns([5, 1], vertical_alignment="bottom")
latest = storage.latest_date()
period = extras.get("period", [])
subline = (f"Updated {long_day(latest)} for the {matchup_span(period)} matchup"
           if latest and period else "No update has run yet")
left.html(f'<div class="masthead"><h1>Fantasy Assistant</h1><p>{subline}</p></div>')
if right.button("Refresh now", width="stretch"):
    refresh("Refreshing")
    st.rerun()

if not rows or not extras:
    st.warning("No data yet. Click **Refresh now** to run the first update.")
    st.stop()

my_team = extras["my_team"]
plan, ideas, tonight_proj = extras["plan"], extras["trades"], extras["tonight"]
news = extras.get("news", {})
mine = [r for r in rows if r.get("rostered_by") == my_team]
st.html(scoreboard(plan, today))


def owner(r: dict) -> str:
    return "You" if r.get("rostered_by") == my_team else (r.get("rostered_by") or "FA")


def injury_label(r: dict) -> str:
    inj = r.get("injury") or ""
    return "" if inj == "ACTIVE" else inj

tab_today, tab_top, tab_team, tab_trades, tab_trends = st.tabs(
    ["Today", "Top 100", "My team", "Trades", "Trends"])

# --- Today --------------------------------------------------------------------
with tab_today:
    todays = [m for m in plan["moves"] if m["day"] == today]
    st.subheader("Today's moves")
    cards = [move_card(f"Move {name} to IR", "He's out, so this frees a roster spot without a drop.", "ir")
             for name in plan["ir_moves"]]
    cards += [move_card(f"Add {m['add']}, {'drop ' + m['drop'] if m['drop'] else 'no drop needed'}",
                        f"{m['add_team']}. "
                        + (f"ESPN: {news[m['add']]['headline']} " if m["add"] in news else "")
                        + f"Adds {m['gain']:.0f} projected lineup points this week.")
              for m in todays]
    if not cards:
        upcoming = plan["moves"][0] if plan["moves"] else None
        cards = [move_card("No move today",
                           f"No pickup adds lineup points today. Next planned: add {upcoming['add']} on "
                           f"{long_day(upcoming['day'])}." if upcoming else
                           "No pickup adds lineup points this week; your lineup is full on the nights that matter.",
                           "quiet")]
    st.html("".join(cards))

    st.subheader("This week's plan")
    show_table(pd.DataFrame([{
        "Day": short_day(m["day"]), "Add": m["add"], "Team": m["add_team"],
        "Drop": m["drop"] or "(open spot)",
        "Projected games": ", ".join(f"{short_day(d)[:3]} {fp:.0f}" for d, fp in m["games"].items()),
        "Gain": round(m["gain"]),
        "Why": f"Minutes from {news[m['add']]['injured']}" if m["add"] in news else "",
    } for m in plan["moves"]]), empty="No pickups planned. Your lineup is full on the nights that matter.")

    st.subheader("Injury openings tonight")
    st.caption("Free agents whose teammate is out or questionable, per ESPN's latest news, and who play tonight.")
    owners_by_name = {r["name"]: r.get("rostered_by") for r in rows}
    show_table(pd.DataFrame(sorted(({
        "Player": mate, "Team": next((r.get("pro_team") for r in rows if r["name"] == mate), ""),
        "Tonight": tonight_proj.get(mate, {}).get(today, 0.0),
        "Covering for": info["injured"], "ESPN note": info["headline"],
    } for mate, info in news.items()
        if not owners_by_name.get(mate) and tonight_proj.get(mate, {}).get(today, 0.0) > 0),
        key=lambda r: -r["Tonight"])), empty="No injury openings among free agents tonight.")

    st.subheader("Open starting slots by night")
    st.dataframe(pd.DataFrame({
        "Night": [short_day(d) for d in plan["days"]],
        "Before plan": [plan["open_slots_before"][d] for d in plan["days"]],
        "After plan": [plan["open_slots_after"][d] for d in plan["days"]],
    }).set_index("Night").T, width="stretch")
    st.caption(f"Streamer spots: {', '.join(plan['streamers'])} (everyone active who isn't in "
               "core_players.txt). A pickup only scores on nights he plays and an eligible starting "
               "slot is open, so the plan uses every add that puts one more game in your lineup.")

# --- Top 100 ------------------------------------------------------------------
with tab_top:
    monday = ranking.last_monday(date.today()).isoformat()
    rank, snap_day, prev_day = weekly(monday, data_version())
    st.caption(f"Ranked by rest-of-season value as of {long_day(snap_day)}, compared with "
               f"{long_day(prev_day) if prev_day else 'no earlier week'}. Your players are shaded.")
    f1, f2, f3 = st.columns([2, 2, 1])
    pos_filter = f1.multiselect("Positions", BASE_POSITIONS)
    owners = sorted({owner(r) for r in rank["core"]})
    owner_filter = f2.multiselect("Owner", owners)
    fa_only = f3.checkbox("Free agents only")

    def keep(r):
        return ((not pos_filter or any(p in positions(r).split("/") for p in pos_filter))
                and (not owner_filter or owner(r) in owner_filter)
                and (not fa_only or not r.get("rostered_by")))

    def rank_frame(rs, with_minutes=False):
        def move(r):
            if r["rank_change"] is None:
                return "new"
            return "—" if r["rank_change"] == 0 else f"{'▲' if r['rank_change'] > 0 else '▼'}{abs(r['rank_change'])}"
        return pd.DataFrame([{
            "Rk": r["rank"], "Move": move(r), "Player": r["name"], "Team": r.get("pro_team"),
            "Pos": positions(r), "FP/G": r["value_fpg"], "ESPN avg": r.get("espn_avg"),
            "Games left": round(r["games_left"]), "ROS": round(r["value_ros"]),
            "Owner": owner(r), "Injury": injury_label(r),
            **({"ΔMPG": r["minutes_change"]} if with_minutes else {}),
        } for r in rs if keep(r)])

    show_table(rank_frame(rank["top"]), height=620, empty="No players match these filters.")
    st.subheader("Watch list")
    st.caption("Ranks 121 to 160 that climbed 15+ spots or gained 4+ minutes a game this week.")
    show_table(rank_frame(rank["watch"], with_minutes=True))
    st.subheader("Fallers")
    st.caption("Top-120 players who dropped 15+ spots this week.")
    show_table(rank_frame(rank["fallers"]))

# --- My team ------------------------------------------------------------------
with tab_team:
    def role(r):
        if r.get("lineup_slot") == "IR":
            return "IR"
        return "streamer" if r["name"] in plan["streamers"] else "core"
    show_table(pd.DataFrame([{
        "Player": r["name"], "Team": r.get("pro_team"), "Pos": positions(r), "Role": role(r),
        "Injury": injury_label(r), "FP/G": r["value_fpg"], "ESPN avg": r.get("espn_avg"),
        "Tonight": tonight_proj.get(r["name"], {}).get(today, 0.0),
        "Games this week": r["games_week"], "ROS": round(r["value_ros"]), "DPM": r["dpm"],
    } for r in sorted(mine, key=lambda r: r["value_ros"], reverse=True)]))
    st.caption("Core players come from core_players.txt and are never dropped. Everyone else "
               "active is a streamer spot.")

# --- Trades -------------------------------------------------------------------
with tab_trades:
    def trade_list(ts: list[dict], empty: str) -> None:
        if not ts:
            st.write(empty)
        for t in ts:
            label = (f"{t['team']}: give {' and '.join(t['give'])}, get {' and '.join(t['get'])} "
                     f"(you {t['my_pct']:+.0%}, them {t['their_pct']:+.0%})")
            with st.expander(label):
                a, b = st.columns(2)
                a.metric("Your side (our ROS)", f"{t['my_gain']:+.0f}", f"{t['my_pct']:+.0%}")
                b.metric("Their side (ESPN)", f"{t['their_gain']:+.0f}", f"{t['their_pct']:+.0%}")
                for label, names in (("You add from free agency", t["my_fill"]), ("You drop", t["my_drop"]),
                                     ("They drop", t["their_drop"]), ("They add from free agency", t["their_fill"])):
                    if names:
                        st.write(f"{label}: **{', '.join(names)}**")

    st.caption("Each one gains you 3 to 15% on our rest-of-season value and looks even or better to "
               "them on ESPN's numbers (season average and projection). Anyone but your untouchables "
               "can go; deals run from 1-for-1 to 2-for-2.")
    st.subheader("Star deals")
    st.caption("A top-30 player on either side.")
    trade_list([t for t in ideas if t.get("star")], "No star deal fits both bands today.")
    st.subheader("Other deals")
    trade_list([t for t in ideas if not t.get("star")], "No other deals fit both bands today.")

    st.subheader("Evaluate any trade")
    others = sorted((r for r in rows if r.get("rostered_by") not in (None, my_team)), key=lambda r: r["name"])
    with st.form("evaluate"):
        give = st.multiselect("You give", sorted(r["name"] for r in mine))
        get = st.multiselect("You get", [r["name"] for r in others],
                             format_func=lambda n: f"{n} ({next(r['rostered_by'] for r in others if r['name'] == n)})")
        submitted = st.form_submit_button("Evaluate")
    if submitted:
        t = trades.evaluate_named(rows, my_team, give, get)
        if "error" in t:
            st.error(t["error"])
        else:
            a, b = st.columns(2)
            a.metric("Your side (our ROS)", f"{t['my_gain']:+.0f}", f"{t['my_pct']:+.0%}")
            b.metric("Their side (ESPN)", f"{t['their_gain']:+.0f}", f"{t['their_pct']:+.0%}")
            for label, names in (("You add from FA (open spot)", t["my_fill"]), ("You must drop", t["my_drop"]),
                                 ("They must drop", t["their_drop"]), ("They add from FA", t["their_fill"])):
                if names:
                    st.write(f"{label}: **{', '.join(names)}**")
            st.info(trades.verdict(t))
            if t["their_pct"] < trades.THEIR_MIN:
                st.warning("They'll likely see this as a loss on ESPN's numbers — expect a no.")

# --- Trends -------------------------------------------------------------------
with tab_trends:
    all_names = sorted(r["name"] for r in rows)
    default = [r["name"] for r in sorted(mine, key=lambda r: r["value_ros"], reverse=True)[:3]]
    picked = st.multiselect("Players (up to 5)", all_names, default=default, max_selections=5)
    shown = [label for label in METRICS
             if st.checkbox(label, value=label in ("FP/G", "Minutes"), key=f"metric_{label}")]
    if picked and shown:
        frame = pd.DataFrame([{"date": h["snapshot_date"], "player": name,
                               **{label: h.get(col) for label, col in METRICS.items()}}
                              for name in picked for h in history(name, data_version())])
        frame["date"] = pd.to_datetime(frame["date"])
        for label in shown:
            st.altair_chart(
                alt.Chart(frame.dropna(subset=[label]), title=label)
                .mark_line(point=alt.OverlayMarkDef(size=36, filled=True), strokeWidth=2.5)
                .encode(x=alt.X("date:T", title=None, axis=alt.Axis(format="%b %d")),
                        y=alt.Y(f"{label}:Q", title=None, scale=alt.Scale(zero=False)),
                        color=alt.Color("player:N", title=None, legend=alt.Legend(orient="top", offset=4, padding=0)),
                        tooltip=["player", alt.Tooltip("date:T", format="%b %d"), f"{label}:Q"])
                .properties(height=280)
                .configure_title(font="Big Shoulders Display", fontSize=22, fontWeight=800,
                                 anchor="start", color="#13294B", offset=2)
                .configure_axis(labelFont="Barlow", labelFontSize=12, labelColor="#5B6B82",
                                gridColor="#E1E6EE", domainColor="#C9D2DE")
                .configure_legend(labelFont="Barlow", labelFontSize=13, labelColor="#13294B"),
                width="stretch",
            )
    st.caption("One point per daily update. DPM is DARKO's overall impact rating, shown as a trend "
               "only; it doesn't feed the fantasy values.")
