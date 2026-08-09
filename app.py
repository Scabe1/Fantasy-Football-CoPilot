from __future__ import annotations

import time
import pandas as pd
import streamlit as st

import sleeper
from rankings import build_consensus, load_uploaded_csv, load_seed_rankings
from engine import match_rankings_to_sleeper, score_available, explain_pick, roster_counts

st.set_page_config(page_title="Gabriel's Draft Copilot", page_icon="🏈", layout="wide")

st.title("🏈 Gabriel's 2026 Draft Copilot")
st.caption("Premier Gridiron Association • 12-team PPR • +0.5 reception premium for TEs")

DEFAULT_USER = "Gabepvm3"
DEFAULT_LEAGUE = "Premier Gridiron Association"

if "rankings" not in st.session_state:
    st.session_state.rankings = None
if "rank_sources" not in st.session_state:
    st.session_state.rank_sources = []
if "last_refresh" not in st.session_state:
    st.session_state.last_refresh = None

with st.sidebar:
    st.header("Connection")
    username = st.text_input("Sleeper username", value=DEFAULT_USER)
    league_name = st.text_input("League name", value=DEFAULT_LEAGUE)
    season = st.text_input("Season", value="2026")
    draft_id_override = st.text_input(
        "Optional Sleeper Draft ID",
        value="",
        help="Paste a draft ID here for a mock/practice draft. Leave blank to use the league draft automatically.",
    ).strip()
    auto_refresh = st.toggle("Auto-refresh draft every 10 sec", value=True)
    st.divider()
    st.header("Rankings")
    uploaded = st.file_uploader("Optional rankings CSV", type=["csv"], help="Columns: player_name, position, rank, optional adp")
    refresh_rankings = st.button("Refresh expert rankings", use_container_width=True)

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

try:
    user, league, draft, my_roster_id = connect(username, league_name, season, draft_id_override)
except Exception as e:
    st.error(f"Sleeper connection problem: {e}")
    st.stop()

if uploaded is not None:
    try:
        st.session_state.rankings = load_uploaded_csv(uploaded)
        st.session_state.rank_sources = ["Uploaded CSV"]
    except Exception as e:
        st.sidebar.error(str(e))

if refresh_rankings or st.session_state.rankings is None:
    with st.spinner("Loading current expert rankings..."):
        try:
            ranks, sources = build_consensus(220)
            st.session_state.rankings = ranks
            st.session_state.rank_sources = sources
            st.session_state.last_refresh = time.strftime("%Y-%m-%d %H:%M:%S")
        except Exception as e:
            st.warning(f"Automatic rankings refresh failed: {e}")
            st.session_state.rankings = load_seed_rankings()
            st.session_state.rank_sources = ["CBS PPR Top 150 snapshot (Aug 9, 2026)"]
            st.session_state.last_refresh = "offline snapshot"

if st.session_state.rankings is None:
    st.session_state.rankings = load_seed_rankings()
    st.session_state.rank_sources = ["CBS PPR Top 150 snapshot (Aug 9, 2026)"]
    st.session_state.last_refresh = "offline snapshot"

try:
    picks = live_picks(draft["draft_id"])
    players = all_players()
except Exception as e:
    st.error(f"Could not read live draft/player data: {e}")
    st.stop()

matched = match_rankings_to_sleeper(st.session_state.rankings, players)
if matched.empty:
    st.error("The ranking list could not be matched to Sleeper players.")
    st.stop()

my_slot = sleeper.draft_slot_for_user(draft, user["user_id"])
if my_slot is None:
    # Co-owner fallback: find slot from roster_id mapping.
    slot_map = draft.get("slot_to_roster_id") or {}
    for slot, rid in slot_map.items():
        if my_roster_id is not None and int(rid) == int(my_roster_id):
            my_slot = int(slot)
            break

teams = int((draft.get("settings") or {}).get("teams") or league.get("total_rosters") or 12)

if draft_id_override:
    st.caption(f"Practice/manual draft mode • Draft ID `{draft.get('draft_id')}`")
rounds = int((draft.get("settings") or {}).get("rounds") or 15)
current_pick = len(picks) + 1
my_pick_numbers = sleeper.snake_pick_numbers(my_slot or 10, teams, rounds)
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

c1, c2, c3, c4 = st.columns(4)
c1.metric("Draft slot", f"#{my_slot or '?'}")
c2.metric("Current overall pick", current_pick)
c3.metric("Your next pick", next_pick if next_pick is not None else "Done")
c4.metric("Players drafted", len(picks))

if st.session_state.rank_sources:
    st.caption("Ranking inputs: " + " + ".join(st.session_state.rank_sources) + (f" • refreshed {st.session_state.last_refresh}" if st.session_state.last_refresh else ""))

if next_pick == current_pick:
    st.success("🔥 YOU ARE ON THE CLOCK")
elif next_pick is not None:
    st.info(f"Your next selection is pick **{next_pick}** ({next_pick - current_pick} picks away).")

st.subheader("🎯 What I would do right now")
if not scored.empty:
    top = scored.iloc[0]
    st.markdown(f"### 1. {top['sleeper_name']} — {top['position']} ({top.get('team','')})")
    st.write(explain_pick(top, my_picks, next_pick))

    if len(scored) > 1:
        second = scored.iloc[1]
        st.markdown(f"**2. {second['sleeper_name']} — {second['position']}**")
        st.caption(explain_pick(second, my_picks, next_pick))
    if len(scored) > 2:
        third = scored.iloc[2]
        st.markdown(f"**3. {third['sleeper_name']} — {third['position']}**")
        st.caption(explain_pick(third, my_picks, next_pick))

st.subheader("Best available / best value")
show = scored.head(30).copy()
if not show.empty:
    show["survive_to_next"] = show["survive_next"].map(lambda x: "—" if pd.isna(x) else f"{100*x:.0f}%")
    cols = ["sleeper_name", "position", "team", "consensus_rank", "adp", "pos_rank", "survive_to_next", "draft_score", "injury_status"]
    show = show[[c for c in cols if c in show.columns]]
    show = show.rename(columns={
        "sleeper_name": "Player",
        "position": "Pos",
        "team": "Team",
        "consensus_rank": "Consensus",
        "adp": "ADP",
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
    st.caption("For slot #10 in a normal 12-team snake, this starts 10 → 15 → 34 → 39 → 58 → 63.")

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
                st.write(f"Yes — if **{best['sleeper_name']}** is still the highest-scoring option, I would not pass only because you already have WRs. {explain_pick(best, my_picks, next_pick)}")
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
            st.write(f"Best TE available: **{te.iloc[0].sleeper_name}**. Remember: your league gives TEs 1.5 points per reception." if not te.empty else "No ranked TE is available.")
        elif "qb" in q:
            qb = scored[scored.position.eq("QB")].head(1)
            st.write(f"Best QB available: **{qb.iloc[0].sleeper_name}**." if not qb.empty else "No ranked QB is available.")
        else:
            best = scored.iloc[0]
            st.write(f"My pick is **{best['sleeper_name']} ({best['position']})**. {explain_pick(best, my_picks, next_pick)}")

st.caption("This is a decision-support tool, not a guarantee. Check late injury/news alerts before locking a pick.")

if auto_refresh and draft.get("status") == "drafting":
    time.sleep(10)
    st.cache_data.clear()
    st.rerun()
