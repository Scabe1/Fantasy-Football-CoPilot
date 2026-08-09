from __future__ import annotations

import re
import time
import pandas as pd
import streamlit as st

import sleeper
from rankings import build_consensus, load_uploaded_csv
from engine import match_rankings_to_sleeper, score_available, explain_pick, roster_counts

BUILD = "v0.3"
DEFAULT_USER = "Gabepvm3"
DEFAULT_LEAGUE = "Premier Gridiron Association"

st.set_page_config(page_title="Gabriel's Draft Copilot", page_icon="🏈", layout="wide")
st.title("🏈 Gabriel's 2026 Draft Copilot")
st.caption(f"Premier Gridiron Association • 12-team PPR • +0.5 reception premium for TEs • Build {BUILD}")


def clean_draft_id(raw: str) -> str:
    """Accept either a bare Sleeper draft ID or a pasted URL containing one."""
    raw = (raw or "").strip()
    if not raw:
        return ""
    found = re.findall(r"\d{15,22}", raw)
    return found[-1] if found else raw


@st.cache_data(ttl=30, show_spinner=False)
def connect(username: str, league_name: str, season: str, draft_id_override: str = ""):
    user, league = sleeper.find_league(username, league_name, season)
    if draft_id_override:
        draft = sleeper.get_draft(draft_id_override)
    else:
        draft = sleeper.choose_draft(league["league_id"])
        draft = sleeper.get_draft(draft["draft_id"])
    rid = sleeper.user_roster_id(league["league_id"], user["user_id"])
    return user, league, draft, rid


@st.cache_data(ttl=8, show_spinner=False)
def live_picks(draft_id: str):
    return sleeper.get_picks(draft_id)


@st.cache_data(ttl=3600, show_spinner=False)
def all_players():
    return sleeper.get_all_players()


@st.cache_data(ttl=3600, show_spinner=False)
def bundled_rankings():
    return build_consensus(240)


with st.sidebar:
    st.header("Connection")
    username = st.text_input("Sleeper username", value=DEFAULT_USER)
    league_name = st.text_input("League name", value=DEFAULT_LEAGUE)
    season = st.text_input("Season", value="2026")
    raw_draft_id = st.text_input(
        "Optional Sleeper Draft ID",
        value="",
        help="For a mock/practice draft, paste the draft ID or the full Sleeper draft URL. Leave blank for the league's official draft.",
    )
    draft_id_override = clean_draft_id(raw_draft_id)
    auto_refresh = st.toggle("Auto-refresh draft every 10 sec", value=True)

    st.divider()
    st.header("Rankings")
    st.success("Default: bundled FantasyPros + Flock consensus")
    use_upload = st.toggle("Use uploaded CSV instead", value=False)
    uploaded = st.file_uploader(
        "CSV override",
        type=["csv"],
        disabled=not use_upload,
        help="Optional advanced override. Normal draft use does not require a CSV upload.",
    )
    st.caption(f"Build {BUILD}")

# Always start from the audited bundled board. A manual upload is an explicit override only.
try:
    rankings, rank_sources = bundled_rankings()
except Exception as e:
    st.error(f"Bundled rankings could not be loaded: {e}")
    st.stop()

if use_upload and uploaded is not None:
    try:
        override = load_uploaded_csv(uploaded)
        if override.empty:
            raise ValueError("The uploaded file produced zero usable player rows.")
        rankings = override
        rank_sources = [f"Uploaded override: {uploaded.name}"]
    except Exception as e:
        st.sidebar.error(f"Upload ignored: {e}")
        st.sidebar.info("Using the bundled FantasyPros + Flock board instead.")

try:
    user, league, draft, my_roster_id = connect(username, league_name, season, draft_id_override)
except Exception as e:
    msg = str(e)
    if draft_id_override and "404" in msg:
        st.error(
            f"Sleeper could not find draft ID `{draft_id_override}`. This usually means the ID was copied incorrectly or the mock was replaced. "
            "Paste the current mock draft URL/ID from Sleeper, or clear the field to use the official league draft."
        )
    else:
        st.error(f"Sleeper connection problem: {e}")
    st.stop()

try:
    picks = live_picks(draft["draft_id"])
    players = all_players()
except Exception as e:
    st.error(f"Could not read live draft/player data: {e}")
    st.stop()

matched = match_rankings_to_sleeper(rankings, players)
if matched.empty:
    st.error("No ranking rows matched to Sleeper players. The app refused to guess player identities.")
    st.caption(f"Ranking sources: {' + '.join(rank_sources)} • input rows: {len(rankings)}")
    st.stop()

my_slot = sleeper.draft_slot_for_user(draft, user["user_id"])
if my_slot is None:
    slot_map = draft.get("slot_to_roster_id") or {}
    for slot, rid in slot_map.items():
        if my_roster_id is not None and int(rid) == int(my_roster_id):
            my_slot = int(slot)
            break

teams = int((draft.get("settings") or {}).get("teams") or league.get("total_rosters") or 12)
rounds = int((draft.get("settings") or {}).get("rounds") or 15)
current_pick = len(picks) + 1
slot_for_math = my_slot or 10
my_pick_numbers = sleeper.snake_pick_numbers(slot_for_math, teams, rounds)
next_pick = next((p for p in my_pick_numbers if p >= current_pick), None)
my_picks = sleeper.roster_from_picks(picks, user["user_id"], my_roster_id)
drafted_ids = sleeper.picked_player_ids(picks)

scored = score_available(
    matched,
    drafted_ids=drafted_ids,
    my_picks=my_picks,
    current_pick=current_pick,
    next_pick=next_pick,
    teams=teams,
    roster_positions=league.get("roster_positions"),
)

if draft_id_override:
    st.caption(f"Practice/manual draft mode • Draft ID `{draft.get('draft_id')}`")

c1, c2, c3, c4 = st.columns(4)
c1.metric("Draft slot", f"#{my_slot or '?'}")
c2.metric("Current overall pick", current_pick)
c3.metric("Your next pick", next_pick if next_pick is not None else "Done")
c4.metric("Players drafted", len(picks))

st.caption("Ranking inputs: " + " + ".join(rank_sources) + f" • {len(matched)} players safely matched to Sleeper")

if next_pick == current_pick:
    st.success("🔥 YOU ARE ON THE CLOCK")
elif next_pick is not None:
    st.info(f"Your next selection is pick **{next_pick}** ({max(next_pick - current_pick, 0)} picks away).")

st.subheader("🎯 What I would do right now")
if scored.empty:
    st.warning("No ranked players are currently available.")
else:
    for n in range(min(3, len(scored))):
        row = scored.iloc[n]
        if n == 0:
            st.markdown(f"### 1. {row['sleeper_name']} — {row['position']} ({row.get('team', '')})")
            st.write(explain_pick(row, my_picks, next_pick))
        else:
            st.markdown(f"**{n + 1}. {row['sleeper_name']} — {row['position']} ({row.get('team', '')})**")
            st.caption(explain_pick(row, my_picks, next_pick))

st.subheader("Best available / best value")
show = scored.head(30).copy()
if not show.empty:
    show["survive_to_next"] = show["survive_next"].map(lambda x: "—" if pd.isna(x) else f"{100*x:.0f}%")
    cols = [
        "sleeper_name", "position", "team", "consensus_rank", "flock_rank", "fp_rank",
        "adp", "pos_rank", "survive_to_next", "draft_score", "injury_status"
    ]
    show = show[[c for c in cols if c in show.columns]]
    show = show.rename(columns={
        "sleeper_name": "Player",
        "position": "Pos",
        "team": "Team",
        "consensus_rank": "Consensus",
        "flock_rank": "Flock",
        "fp_rank": "FantasyPros",
        "adp": "Market Est.",
        "pos_rank": "Pos Rank",
        "survive_to_next": "Chance survives",
        "draft_score": "Copilot Score",
        "injury_status": "Injury",
    })
    st.dataframe(show, hide_index=True, use_container_width=True)

left, right = st.columns(2)
with left:
    st.subheader("Your roster so far")
    if not my_picks:
        st.caption("No picks yet.")
    else:
        mine = []
        for p in my_picks:
            md = p.get("metadata") or {}
            mine.append({
                "Pick": p.get("pick_no"),
                "Player": " ".join(x for x in [md.get("first_name"), md.get("last_name")] if x),
                "Pos": md.get("position"),
                "Team": md.get("team"),
            })
        st.dataframe(pd.DataFrame(mine), hide_index=True, use_container_width=True)
        st.caption("Roster counts: " + ", ".join(f"{k} {v}" for k, v in roster_counts(my_picks).items()))

with right:
    st.subheader("Your upcoming snake picks")
    upcoming = [p for p in my_pick_numbers if p >= current_pick][:6]
    st.write(" → ".join(str(x) for x in upcoming) if upcoming else "Draft complete")
    if my_slot:
        st.caption(f"This mock is using slot #{my_slot} in a {teams}-team snake draft.")
    else:
        st.caption("Sleeper did not expose your slot, so pick calculations are using the league default slot #10.")

st.subheader("Ask the draft bot")
question = st.text_input("Example: 'I already have two WRs — should I still take the WR at the top?'", key="draft_q")
if question:
    q = question.lower()
    if scored.empty:
        st.write("No available rankings to evaluate.")
    else:
        top3 = scored.head(3)
        names = ", ".join(f"{r.sleeper_name} ({r.position})" for _, r in top3.iterrows())
        if "two wr" in q or "2 wr" in q or "another wr" in q or "second wr" in q:
            best = top3.iloc[0]
            if best["position"] == "WR":
                st.write(f"Yes — I would not pass only because you already have WRs. **{best['sleeper_name']}** is still the highest-scoring option. {explain_pick(best, my_picks, next_pick)}")
            else:
                st.write(f"I would lean **{best['sleeper_name']} ({best['position']})** right now. The current top three are {names}.")
        elif "rb" in q:
            rb = scored[scored.position.eq("RB")].head(1)
            st.write(f"Best RB available: **{rb.iloc[0].sleeper_name}**." if not rb.empty else "No ranked RB is available.")
        elif "wr" in q:
            wr = scored[scored.position.eq("WR")].head(1)
            st.write(f"Best WR available: **{wr.iloc[0].sleeper_name}**." if not wr.empty else "No ranked WR is available.")
        elif "te" in q:
            te = scored[scored.position.eq("TE")].head(1)
            st.write(f"Best TE available: **{te.iloc[0].sleeper_name}**. Your league gives TEs 1.5 points per reception." if not te.empty else "No ranked TE is available.")
        elif "qb" in q:
            qb = scored[scored.position.eq("QB")].head(1)
            st.write(f"Best QB available: **{qb.iloc[0].sleeper_name}**." if not qb.empty else "No ranked QB is available.")
        else:
            best = scored.iloc[0]
            st.write(f"My pick is **{best['sleeper_name']} ({best['position']})**. {explain_pick(best, my_picks, next_pick)}")

st.caption("Decision-support only. Check late injury/news alerts before locking a pick.")

if auto_refresh and draft.get("status") == "drafting":
    time.sleep(10)
    st.cache_data.clear()
    st.rerun()
