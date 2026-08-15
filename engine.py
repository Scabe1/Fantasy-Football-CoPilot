from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter
import pandas as pd
from rapidfuzz import fuzz


def normalize_name(name: str) -> str:
    s = unicodedata.normalize("NFKD", str(name)).encode("ascii", "ignore").decode().lower()
    s = s.replace("'", "").replace("’", "")
    s = re.sub(r"\b(jr|sr|ii|iii|iv)\.?\b", "", s)
    s = re.sub(r"[^a-z0-9]+", " ", s).strip()
    return re.sub(r"\s+", " ", s)


def _team_norm(team: str) -> str:
    return str(team or "").upper().replace("JAX", "JAC")


def match_rankings_to_sleeper(rankings: pd.DataFrame, players: dict[str, dict]) -> pd.DataFrame:
    pool = []
    for pid, p in players.items():
        pos = p.get("position")
        if pos not in {"QB", "RB", "WR", "TE", "K"}:
            continue
        full = p.get("full_name") or " ".join(x for x in [p.get("first_name"), p.get("last_name")] if x)
        if not full:
            continue
        pool.append({
            "player_id": str(pid), "sleeper_name": full, "norm": normalize_name(full),
            "position": pos, "team": p.get("team") or "FA",
            "sleeper_rank": pd.to_numeric(p.get("search_rank"), errors="coerce"),
            "injury_status": p.get("injury_status") or "", "status": p.get("status") or "",
        })
    pool_df = pd.DataFrame(pool)
    matched = []
    for _, r in rankings.iterrows():
        name = str(r.get("player_name") or "")
        pos = str(r.get("position") or "").upper()
        source_team = _team_norm(r.get("team") if "team" in r.index else r.get("source_team"))
        norm = normalize_name(name)
        candidates = pool_df[pool_df["position"].eq(pos)].copy() if pos else pool_df.copy()
        if candidates.empty or not norm:
            continue
        exact = candidates[candidates["norm"].eq(norm)]
        if len(exact) == 1:
            best, method, confidence = exact.iloc[0], "exact", 100.0
        elif len(exact) > 1:
            same_team = exact[exact["team"].map(_team_norm).eq(source_team)] if source_team else exact.iloc[0:0]
            if len(same_team) != 1:
                continue
            best, method, confidence = same_team.iloc[0], "exact+team", 100.0
        else:
            candidates["name_score"] = candidates["norm"].map(lambda x: fuzz.ratio(norm, x))
            candidates["team_bonus"] = candidates["team"].map(_team_norm).eq(source_team).astype(int) * 4 if source_team else 0
            candidates["match_score"] = candidates["name_score"] + candidates["team_bonus"]
            candidates = candidates.sort_values("match_score", ascending=False)
            top = candidates.iloc[0]
            second = float(candidates.iloc[1]["match_score"]) if len(candidates) > 1 else 0.0
            if float(top["name_score"]) < 91 or float(top["match_score"]) - second < 6:
                continue
            best, method, confidence = top, "fuzzy-safe", float(top["name_score"])
        row = r.to_dict()
        row.update(best.drop(labels=[c for c in ["name_score", "team_bonus", "match_score"] if c in best.index]).to_dict())
        row["match_method"], row["match_confidence"] = method, confidence
        matched.append(row)
    out = pd.DataFrame(matched)
    if out.empty:
        return out
    return out.sort_values("consensus_rank").drop_duplicates("player_id").reset_index(drop=True)


def roster_counts(my_picks: list[dict]) -> Counter:
    c = Counter()
    for p in my_picks:
        pos = (p.get("metadata") or {}).get("position")
        if pos:
            c[pos] += 1
    return c


def roster_build_label(my_picks: list[dict], round_no: int) -> str:
    c = roster_counts(my_picks)
    if round_no <= 7 and c["RB"] == 1 and c["WR"] >= 2:
        return "Anchor/Hero RB shape"
    if round_no <= 6 and c["RB"] >= 2 and len(my_picks) <= 5:
        return "Robust/Balanced RB shape"
    if round_no >= 4 and c["RB"] == 0:
        return "Zero-RB-ish shape"
    return "Flexible best-value build"


def _starter_targets(roster_positions):
    rp = roster_positions or ["QB", "RB", "RB", "WR", "WR", "TE", "FLEX", "FLEX", "K", "DEF"]
    c = Counter(x for x in rp if x in {"QB", "RB", "WR", "TE"})
    flex = sum(1 for x in rp if x in {"FLEX", "WRRB_FLEX", "REC_FLEX"})
    c["RB"] += math.floor(flex / 2); c["WR"] += math.ceil(flex / 2)
    return dict(c)


def _need_score(pos, counts, targets, round_no):
    deficit = max(targets.get(pos, 0) - counts.get(pos, 0), 0)
    score = min(deficit, 2) * 4.0
    if pos == "QB" and counts[pos] >= 1: score -= 16 if round_no <= 10 else 8
    if pos == "TE" and counts[pos] >= 1: score -= 9 if round_no <= 9 else 3
    if pos in {"RB", "WR"} and counts[pos] >= 4 and round_no <= 8: score -= 4
    return score


def _qb_opportunity_cost(pos, counts, round_no):
    if pos != "QB": return 0.0
    if counts["QB"] >= 1: return -18.0
    if round_no <= 2: return -18.0
    if round_no == 3: return -11.0
    if round_no == 4: return -7.0
    if round_no <= 6: return -3.0
    return 0.0


def _strategy_bonus(pos, counts, round_no):
    if round_no <= 7 and counts["RB"] == 1 and counts["WR"] >= 2:
        return {"WR": 2.5, "TE": 1.5, "RB": -2.0}.get(pos, 0.0)
    if round_no <= 6 and counts["RB"] >= 2:
        return {"WR": 2.5, "TE": 1.0, "RB": -3.0}.get(pos, 0.0)
    if round_no >= 4 and counts["RB"] == 0:
        return 2.0 if pos == "RB" else 0.0
    return 0.0


def _stack_bonus(pos, team, my_picks):
    team = _team_norm(team)
    if not team or team == "FA": return 0.0
    for p in my_picks:
        md = p.get("metadata") or {}
        my_pos, my_team = md.get("position"), _team_norm(md.get("team"))
        if my_team != team: continue
        if pos == "QB" and my_pos in {"WR", "TE"}: return 1.5
        if pos in {"WR", "TE"} and my_pos == "QB": return 1.5
    return 0.0


def _tep_bonus(pos, pos_rank):
    # TEP matters, but it is not allowed to turn an ordinary TE into a forced pick.
    if pos != "TE": return 0.0
    if pos_rank <= 3: return 8.0
    if pos_rank <= 6: return 5.0
    if pos_rank <= 10: return 3.0
    if pos_rank <= 16: return 1.5
    return 0.5


def _scarcity_bonus(df, idx, pos):
    same = df[df["position"].eq(pos)].sort_values("consensus_rank").reset_index()
    where = same.index[same["index"].eq(idx)].tolist()
    if not where or where[0] + 1 >= len(same): return 0.0
    i = where[0]
    gap = float(same.loc[i + 1, "consensus_rank"] - same.loc[i, "consensus_rank"])
    return min(max(gap - 1.0, 0.0) * 1.3, 7.0)


def survive_probability(market_rank, decision_pick, current_pick):
    if market_rank is None or pd.isna(market_rank) or decision_pick is None: return None
    sigma = max(4.5, min(16.0, float(market_rank) * 0.13))
    z = (decision_pick - float(market_rank)) / sigma
    drafted_by_then = 0.5 * (1 + math.erf(z / math.sqrt(2)))
    return max(0.0, min(1.0, 1.0 - drafted_by_then))


def score_available(rankings, drafted_ids, my_picks, current_pick, next_pick, teams, roster_positions):
    if rankings.empty: return rankings
    df = rankings[~rankings["player_id"].astype(str).isin({str(x) for x in drafted_ids})].copy()
    df = df[df["position"].isin(["QB", "RB", "WR", "TE"])].copy()
    if df.empty: return df
    for c in ["consensus_rank", "flock_rank", "fp_rank", "adp", "sleeper_rank"]:
        if c in df.columns:
            df[c] = pd.to_numeric(df[c], errors="coerce")
    df["market_rank"] = df["sleeper_rank"].where(df["sleeper_rank"].between(1, 400), df["adp"])
    df["expert_vs_sleeper"] = df["market_rank"] - df["consensus_rank"]
    df["fp_vs_sleeper"] = df["market_rank"] - df["fp_rank"] if "fp_rank" in df.columns else pd.NA
    df["flock_vs_sleeper"] = df["market_rank"] - df["flock_rank"] if "flock_rank" in df.columns else pd.NA
    df = df.sort_values("consensus_rank").reset_index(drop=True)
    df["pos_rank"] = df.groupby("position").cumcount() + 1
    counts = roster_counts(my_picks); targets = _starter_targets(roster_positions)
    round_no = max(1, math.ceil(current_pick / teams))
    df["quality"] = (100 - (df["consensus_rank"] - 1) * 0.62).clip(lower=0)
    df["rank_value"] = (current_pick - df["consensus_rank"]).clip(-18, 30) * 0.9
    df["market_value"] = (current_pick - df["market_rank"]).clip(-18, 30).fillna(0) * 0.45
    df["need_bonus"] = [_need_score(p, counts, targets, round_no) for p in df["position"]]
    df["qb_cost"] = [_qb_opportunity_cost(p, counts, round_no) for p in df["position"]]
    df["strategy_bonus"] = [_strategy_bonus(p, counts, round_no) for p in df["position"]]
    df["stack_bonus"] = [_stack_bonus(p, t, my_picks) for p, t in zip(df["position"], df["team"])]
    df["tep_bonus"] = [_tep_bonus(p, int(r)) for p, r in zip(df["position"], df["pos_rank"])]
    df["scarcity_bonus"] = [_scarcity_bonus(df, i, p) for i, p in zip(df.index, df["position"])]
    probs = [survive_probability(r, next_pick, current_pick) for r in df["market_rank"]]
    df["survive_next"] = probs
    df["urgency_bonus"] = [0 if p is None else (1-p)*7.0 for p in probs]
    def injury_penalty(x):
        x = (x or "").lower()
        if "out" in x or "ir" in x or "pup" in x: return -16.0
        if "doubt" in x: return -8.0
        if "question" in x: return -2.5
        return 0.0
    df["injury_penalty"] = df.get("injury_status", "").map(injury_penalty)
    df["draft_score"] = df[["quality","rank_value","market_value","need_bonus","qb_cost","strategy_bonus","stack_bonus","tep_bonus","scarcity_bonus","urgency_bonus","injury_penalty"]].sum(axis=1)
    return df.sort_values(["draft_score","consensus_rank"], ascending=[False,True]).reset_index(drop=True)


def action_label(row):
    p = row.get("survive_next")
    if p is None or pd.isna(p): return "VALUE CALL"
    if p < .25: return "TAKE NOW"
    if p > .72: return "WAIT CANDIDATE"
    return "COIN FLIP"


def _market_read(row):
    if pd.isna(row.get("market_rank")):
        return None
    market = float(row["market_rank"])
    expert = float(row["consensus_rank"])
    gap = market - expert
    if gap >= 8:
        return f"experts are about {gap:.0f} spots higher than the Sleeper board — a meaningful room discount"
    if gap >= 4:
        return f"experts are about {gap:.0f} spots higher than Sleeper — modest value versus the room"
    if gap <= -8:
        return f"Sleeper is about {abs(gap):.0f} spots more aggressive than the experts — do not reach just to follow the room"
    if gap <= -4:
        return f"Sleeper is about {abs(gap):.0f} spots ahead of the expert consensus"
    return "the expert board and Sleeper market are broadly aligned"


def explain_pick(row, my_picks, next_pick):
    pos, rank, p = row["position"], row["consensus_rank"], row.get("survive_next")
    reasons = [f"FantasyPros/Flock consensus around #{rank:.1f}"]
    if not pd.isna(row.get("fp_rank")): reasons.append(f"FantasyPros #{float(row['fp_rank']):.0f}")
    if not pd.isna(row.get("flock_rank")): reasons.append(f"Flock #{float(row['flock_rank']):.1f}")
    if not pd.isna(row.get("sleeper_rank")): reasons.append(f"Sleeper board about #{float(row['sleeper_rank']):.0f}")
    market_read = _market_read(row)
    if market_read: reasons.append(market_read)
    if row.get("qb_cost",0) <= -7: reasons.append("1QB opportunity cost pushes quarterbacks down here")
    if row.get("stack_bonus",0) > 0: reasons.append("small QB-pass-catcher stack tiebreaker")
    if row.get("tep_bonus",0) >= 3: reasons.append("1.5 PPR for TE receptions gives him a modest league-specific bump")
    if row.get("scarcity_bonus",0) >= 3: reasons.append(f"there is a tier drop behind him at {pos}")
    if row.get("need_bonus",0) >= 4: reasons.append(f"he fills a meaningful {pos} roster need")
    if p is not None and next_pick is not None:
        if p < .2: reasons.append(f"very unlikely to survive to your following pick {next_pick}")
        elif p < .45: reasons.append(f"real chance he is gone before pick {next_pick}")
        elif p > .75: reasons.append(f"good chance he survives to pick {next_pick}, so waiting is plausible")
    return "; ".join(reasons) + "."


def choose_routes(scored: pd.DataFrame) -> list[tuple[str, pd.Series, str]]:
    if scored.empty:
        return []
    routes = []
    used = set()
    value_pool = scored.sort_values(["consensus_rank", "draft_score"], ascending=[True, False])
    best_value = value_pool.iloc[0]
    routes.append(("Best Value", best_value, "Best pure FantasyPros/Flock expert-board value available.")); used.add(best_value.player_id)

    leverage = scored.copy()
    leverage["leverage_score"] = leverage["draft_score"] + leverage["survive_next"].fillna(.5).map(lambda p: (1-p)*10)
    for _, r in leverage.sort_values("leverage_score", ascending=False).iterrows():
        if r.player_id not in used:
            routes.append(("Turn Leverage", r, "Take the strong player under more immediate Sleeper market pressure and try to let a nearby value fall back.")); used.add(r.player_id); break

    for _, r in scored.iterrows():
        if r.player_id not in used:
            routes.append(("My Pick", r, "Highest total Copilot score after expert value, Sleeper market, roster build, TEP, QB cost, scarcity, stacks and survival.")); used.add(r.player_id); break

    top_pos = scored.iloc[0].position
    pivot_pool = scored[~scored["position"].eq(top_pos)]
    for _, r in pivot_pool.iterrows():
        if r.player_id not in used:
            routes.append(("Roster Pivot", r, f"Best strong alternative away from {top_pos} if you want a different build path.")); used.add(r.player_id); break
    return routes[:4]


def projected_next_options(scored: pd.DataFrame, chosen_player_id: str, limit: int = 4) -> pd.DataFrame:
    if scored.empty:
        return scored
    pool = scored[scored["player_id"].astype(str) != str(chosen_player_id)].copy()
    pool = pool[pool["survive_next"].fillna(.5) >= .35]
    if pool.empty:
        return pool
    pool["next_pick_score"] = pool["draft_score"] + pool["survive_next"].fillna(.5) * 8
    diverse = pool.sort_values("next_pick_score", ascending=False).groupby("position", as_index=False).head(1)
    diverse = diverse.sort_values("next_pick_score", ascending=False)
    if len(diverse) < limit:
        extra = pool[~pool.player_id.isin(diverse.player_id)].sort_values("next_pick_score", ascending=False)
        diverse = pd.concat([diverse, extra]).drop_duplicates("player_id")
    return diverse.head(limit)
