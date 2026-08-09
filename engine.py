from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter
import numpy as np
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
    """Attach canonical Sleeper player IDs using conservative full-name matching.

    Rule: wrong player is worse than no player. We do NOT match on first initial + surname.
    Exact normalized full name wins. Fuzzy fallback requires same position, a very high
    name score, and a clear margin over the second-best candidate. Team is used as a
    confidence boost/tie-breaker when the source provides it.
    """
    pool = []
    for pid, p in players.items():
        pos = p.get("position")
        if pos not in {"QB", "RB", "WR", "TE", "K"}:
            continue
        full = p.get("full_name") or " ".join(x for x in [p.get("first_name"), p.get("last_name")] if x)
        if not full:
            continue
        pool.append({
            "player_id": str(pid),
            "sleeper_name": full,
            "norm": normalize_name(full),
            "position": pos,
            "team": p.get("team") or "FA",
            "injury_status": p.get("injury_status") or "",
            "status": p.get("status") or "",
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
            best = exact.iloc[0]
            method = "exact"
            confidence = 100.0
        elif len(exact) > 1:
            same_team = exact[exact["team"].map(_team_norm).eq(source_team)] if source_team else exact.iloc[0:0]
            if len(same_team) != 1:
                continue
            best = same_team.iloc[0]
            method = "exact+team"
            confidence = 100.0
        else:
            candidates["name_score"] = candidates["norm"].map(lambda x: fuzz.ratio(norm, x))
            if source_team:
                candidates["team_bonus"] = candidates["team"].map(_team_norm).eq(source_team).astype(int) * 4
            else:
                candidates["team_bonus"] = 0
            candidates["match_score"] = candidates["name_score"] + candidates["team_bonus"]
            candidates = candidates.sort_values("match_score", ascending=False)
            top = candidates.iloc[0]
            second_score = float(candidates.iloc[1]["match_score"]) if len(candidates) > 1 else 0.0
            # High threshold + margin prevents Bijan/Brian or Jonathan/J.J. type errors.
            if float(top["name_score"]) < 91 or float(top["match_score"]) - second_score < 6:
                continue
            best = top
            method = "fuzzy-safe"
            confidence = float(top["name_score"])

        row = r.to_dict()
        row.update(best.drop(labels=[c for c in ["name_score", "team_bonus", "match_score"] if c in best.index]).to_dict())
        row["match_method"] = method
        row["match_confidence"] = confidence
        matched.append(row)

    out = pd.DataFrame(matched)
    if out.empty:
        return out
    # One canonical Sleeper ID may only appear once. Prefer the best consensus row.
    out = out.sort_values("consensus_rank").drop_duplicates(subset=["player_id"], keep="first")
    return out.reset_index(drop=True)


def roster_counts(my_picks: list[dict]) -> Counter:
    c = Counter()
    for p in my_picks:
        pos = (p.get("metadata") or {}).get("position")
        if pos:
            c[pos] += 1
    return c


def _starter_targets(roster_positions: list[str] | None) -> dict[str, int]:
    rp = roster_positions or ["QB", "RB", "RB", "WR", "WR", "TE", "FLEX", "FLEX", "K", "DEF"]
    c = Counter(x for x in rp if x in {"QB", "RB", "WR", "TE"})
    flex = sum(1 for x in rp if x in {"FLEX", "WRRB_FLEX", "REC_FLEX"})
    c["RB"] += math.floor(flex / 2)
    c["WR"] += math.ceil(flex / 2)
    return dict(c)


def _need_score(pos: str, counts: Counter, targets: dict[str, int], round_no: int) -> float:
    have = counts.get(pos, 0)
    target = targets.get(pos, 0)
    deficit = max(target - have, 0)
    score = min(deficit, 2) * 4.0
    if pos == "QB":
        if have >= 1:
            score -= 10 if round_no <= 10 else 5
        elif round_no <= 3:
            score -= 3
    elif pos == "TE":
        if have >= 1:
            score -= 7 if round_no <= 9 else 2
    elif pos in {"RB", "WR"} and have >= 4 and round_no <= 8:
        score -= 4
    return score


def _tep_bonus(pos: str, pos_rank: int) -> float:
    if pos != "TE":
        return 0.0
    if pos_rank <= 3:
        return 12.0
    if pos_rank <= 6:
        return 8.0
    if pos_rank <= 10:
        return 5.0
    if pos_rank <= 16:
        return 2.5
    return 1.0


def _scarcity_bonus(df: pd.DataFrame, idx: int, pos: str) -> float:
    same = df[df["position"].eq(pos)].sort_values("consensus_rank").reset_index()
    where = same.index[same["index"].eq(idx)].tolist()
    if not where or where[0] + 1 >= len(same):
        return 0.0
    i = where[0]
    gap = float(same.loc[i + 1, "consensus_rank"] - same.loc[i, "consensus_rank"])
    return min(max(gap - 1.0, 0.0) * 1.3, 7.0)


def survive_probability(adp: float | None, next_pick: int | None, current_pick: int) -> float | None:
    if adp is None or pd.isna(adp) or next_pick is None:
        return None
    sigma = max(4.5, min(16.0, float(adp) * 0.13))
    z = (next_pick - float(adp)) / sigma
    cdf = 0.5 * (1 + math.erf(z / math.sqrt(2)))
    return max(0.0, min(1.0, 1.0 - cdf))


def score_available(rankings: pd.DataFrame, drafted_ids: set[str], my_picks: list[dict], current_pick: int,
                    next_pick: int | None, teams: int, roster_positions: list[str] | None) -> pd.DataFrame:
    if rankings.empty:
        return rankings
    df = rankings[~rankings["player_id"].astype(str).isin({str(x) for x in drafted_ids})].copy()
    df = df[df["position"].isin(["QB", "RB", "WR", "TE"])].copy()
    if df.empty:
        return df

    df["consensus_rank"] = pd.to_numeric(df["consensus_rank"], errors="coerce")
    if "adp" not in df.columns:
        df["adp"] = np.nan
    df["adp"] = pd.to_numeric(df["adp"], errors="coerce")
    df = df.sort_values("consensus_rank").reset_index(drop=True)
    df["pos_rank"] = df.groupby("position").cumcount() + 1

    counts = roster_counts(my_picks)
    targets = _starter_targets(roster_positions)
    round_no = max(1, math.ceil(current_pick / teams))
    df["quality"] = (100 - (df["consensus_rank"] - 1) * 0.62).clip(lower=0)
    df["rank_value"] = (current_pick - df["consensus_rank"]).clip(-18, 30) * 0.9
    df["adp_value"] = (current_pick - df["adp"]).clip(-18, 30).fillna(0) * 0.45
    df["need_bonus"] = [_need_score(pos, counts, targets, round_no) for pos in df["position"]]
    df["tep_bonus"] = [_tep_bonus(pos, int(pr)) for pos, pr in zip(df["position"], df["pos_rank"])]
    df["scarcity_bonus"] = [_scarcity_bonus(df, idx, pos) for idx, pos in zip(df.index, df["position"])]
    probs = [survive_probability(adp, next_pick, current_pick) for adp in df["adp"]]
    df["survive_next"] = probs
    df["urgency_bonus"] = [0 if p is None else (1 - p) * 7.0 for p in probs]

    def injury_penalty(x: str) -> float:
        x = (x or "").lower()
        if "out" in x or "ir" in x or "pup" in x:
            return -16.0
        if "doubt" in x:
            return -8.0
        if "question" in x:
            return -2.5
        return 0.0

    df["injury_penalty"] = df.get("injury_status", "").map(injury_penalty)
    df["draft_score"] = (df["quality"] + df["rank_value"] + df["adp_value"] + df["need_bonus"] +
                         df["tep_bonus"] + df["scarcity_bonus"] + df["urgency_bonus"] + df["injury_penalty"])
    return df.sort_values(["draft_score", "consensus_rank"], ascending=[False, True]).reset_index(drop=True)


def explain_pick(row: pd.Series, my_picks: list[dict], next_pick: int | None) -> str:
    pos = row["position"]
    rank = row["consensus_rank"]
    adp = row.get("adp")
    p = row.get("survive_next")
    reasons = [f"multi-source value around #{rank:.1f}"]
    if row.get("fp_rank") is not None and not pd.isna(row.get("fp_rank")):
        reasons.append(f"FantasyPros #{float(row['fp_rank']):.0f}")
    if row.get("flock_rank") is not None and not pd.isna(row.get("flock_rank")):
        reasons.append(f"Flock #{float(row['flock_rank']):.1f}")
    if adp is not None and not pd.isna(adp):
        reasons.append(f"fallback market estimate about {float(adp):.0f}")
    if row.get("tep_bonus", 0) >= 5:
        reasons.append("your +0.5 TE reception premium materially boosts him")
    if row.get("scarcity_bonus", 0) >= 3:
        reasons.append(f"there is a tier drop behind him at {pos}")
    if row.get("need_bonus", 0) >= 4:
        reasons.append(f"he fills a meaningful {pos} roster need")
    if p is not None and next_pick is not None:
        if p < 0.2:
            reasons.append(f"he is very unlikely to survive to pick {next_pick}")
        elif p < 0.45:
            reasons.append(f"there is a real chance he is gone before pick {next_pick}")
        elif p > 0.75:
            reasons.append(f"there is a decent chance he survives to pick {next_pick}")
    return "; ".join(reasons) + "."
