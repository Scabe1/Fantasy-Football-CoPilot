from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter
import numpy as np
import pandas as pd
from rapidfuzz import fuzz


def normalize_name(name: str) -> str:
    name = unicodedata.normalize("NFKD", str(name)).encode("ascii", "ignore").decode().lower()
    name = re.sub(r"\b(jr|sr|ii|iii|iv)\.?\b", "", name)
    name = re.sub(r"[^a-z0-9]+", " ", name).strip()
    return re.sub(r"\s+", " ", name)


def first_initial_last(name: str) -> tuple[str, str]:
    parts = normalize_name(name).split()
    if not parts:
        return "", ""
    return parts[0][:1], parts[-1]


def match_rankings_to_sleeper(rankings: pd.DataFrame, players: dict[str, dict]) -> pd.DataFrame:
    pool = []
    for pid, p in players.items():
        pos = p.get("position")
        if pos not in {"QB", "RB", "WR", "TE", "K"}:
            continue
        full = p.get("full_name") or " ".join(x for x in [p.get("first_name"), p.get("last_name")] if x)
        if not full:
            continue
        ini, last = first_initial_last(full)
        pool.append({
            "player_id": str(pid),
            "sleeper_name": full,
            "norm": normalize_name(full),
            "initial": ini,
            "last": last,
            "position": pos,
            "team": p.get("team") or "FA",
            "injury_status": p.get("injury_status") or "",
            "status": p.get("status") or "",
        })
    pool_df = pd.DataFrame(pool)

    matched = []
    for _, r in rankings.iterrows():
        name = str(r["player_name"])
        pos = str(r.get("position") or "").upper()
        norm = normalize_name(name)
        ini, last = first_initial_last(name)
        candidates = pool_df[pool_df["position"].eq(pos)] if pos else pool_df

        # Exact full name.
        exact = candidates[candidates["norm"].eq(norm)]
        if len(exact) == 1:
            best = exact.iloc[0]
        else:
            # Initial + last name works for CBS-style abbreviated names.
            il = candidates[(candidates["initial"].eq(ini)) & (candidates["last"].eq(last))]
            if len(il) == 1:
                best = il.iloc[0]
            else:
                if candidates.empty:
                    continue
                scores = candidates["norm"].map(lambda x: fuzz.ratio(norm, x))
                j = scores.idxmax()
                if scores.loc[j] < 72:
                    continue
                best = candidates.loc[j]
        row = r.to_dict()
        row.update(best.to_dict())
        matched.append(row)

    out = pd.DataFrame(matched)
    if out.empty:
        return out
    return out.drop_duplicates(subset=["player_id"]).reset_index(drop=True)


def roster_counts(my_picks: list[dict]) -> Counter:
    c = Counter()
    for p in my_picks:
        pos = (p.get("metadata") or {}).get("position")
        if pos:
            c[pos] += 1
    return c


def _starter_targets(roster_positions: list[str] | None) -> dict[str, int]:
    # Sleeper gives positions like QB, RB, RB, WR, WR, TE, FLEX, BN...
    rp = roster_positions or ["QB", "RB", "RB", "WR", "WR", "TE", "FLEX", "FLEX", "K", "DEF"]
    c = Counter(x for x in rp if x in {"QB", "RB", "WR", "TE"})
    flex = sum(1 for x in rp if x in {"FLEX", "WRRB_FLEX", "REC_FLEX"})
    # Allocate flex pressure mostly to RB/WR; don't force positions, just nudge.
    c["RB"] += math.floor(flex / 2)
    c["WR"] += math.ceil(flex / 2)
    return dict(c)


def _need_score(pos: str, counts: Counter, targets: dict[str, int], round_no: int) -> float:
    have = counts.get(pos, 0)
    target = targets.get(pos, 0)
    deficit = max(target - have, 0)
    score = min(deficit, 2) * 4.0

    # Avoid overcorrecting early; elite value can still beat need.
    if pos == "QB":
        if have >= 1:
            score -= 10 if round_no <= 10 else 5
        elif round_no <= 3:
            score -= 3
    elif pos == "TE":
        if have >= 1:
            score -= 7 if round_no <= 9 else 2
    elif pos in {"RB", "WR"}:
        if have >= 4 and round_no <= 8:
            score -= 4
    return score


def _tep_bonus(pos: str, pos_rank: int) -> float:
    if pos != "TE":
        return 0.0
    # 1.5 PPR TEP changes the replacement gap most for high-volume TEs.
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
    if not where:
        return 0.0
    i = where[0]
    if i + 1 >= len(same):
        return 0.0
    gap = float(same.loc[i + 1, "consensus_rank"] - same.loc[i, "consensus_rank"])
    return min(max(gap - 1.0, 0.0) * 1.3, 7.0)


def survive_probability(adp: float | None, next_pick: int | None, current_pick: int) -> float | None:
    if adp is None or pd.isna(adp) or next_pick is None:
        return None
    # Approximate draft-position spread. Higher ADP numbers have broader variance.
    sigma = max(4.5, min(16.0, float(adp) * 0.13))
    z = (next_pick - float(adp)) / sigma
    cdf = 0.5 * (1 + math.erf(z / math.sqrt(2)))
    # CDF ~= probability player is drafted by next_pick; survival is the complement.
    return max(0.0, min(1.0, 1.0 - cdf))


def score_available(
    rankings: pd.DataFrame,
    drafted_ids: set[str],
    my_picks: list[dict],
    current_pick: int,
    next_pick: int | None,
    teams: int,
    roster_positions: list[str] | None,
) -> pd.DataFrame:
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

    # Strongest component: how highly experts value the player *now*.
    # Convert rank to a smooth 0-100 quality score.
    df["quality"] = 100 - (df["consensus_rank"] - 1) * 0.62
    df["quality"] = df["quality"].clip(lower=0)

    # Value relative to the current pick and market ADP.
    df["rank_value"] = (current_pick - df["consensus_rank"]).clip(-18, 30) * 0.9
    df["adp_value"] = (current_pick - df["adp"]).clip(-18, 30).fillna(0) * 0.45

    df["need_bonus"] = [
        _need_score(pos, counts, targets, round_no) for pos in df["position"]
    ]
    df["tep_bonus"] = [
        _tep_bonus(pos, int(pr)) for pos, pr in zip(df["position"], df["pos_rank"])
    ]
    df["scarcity_bonus"] = [
        _scarcity_bonus(df, idx, pos) for idx, pos in zip(df.index, df["position"])
    ]

    probs = [survive_probability(adp, next_pick, current_pick) for adp in df["adp"]]
    df["survive_next"] = probs
    # If he is unlikely to make it back, boost him now. If likely, allow patience.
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
    df["draft_score"] = (
        df["quality"]
        + df["rank_value"]
        + df["adp_value"]
        + df["need_bonus"]
        + df["tep_bonus"]
        + df["scarcity_bonus"]
        + df["urgency_bonus"]
        + df["injury_penalty"]
    )
    return df.sort_values(["draft_score", "consensus_rank"], ascending=[False, True]).reset_index(drop=True)


def explain_pick(row: pd.Series, my_picks: list[dict], next_pick: int | None) -> str:
    pos = row["position"]
    rank = row["consensus_rank"]
    adp = row.get("adp")
    p = row.get("survive_next")
    reasons = [f"consensus value around #{rank:.1f}"]
    if adp is not None and not pd.isna(adp):
        reasons.append(f"market ADP about {float(adp):.1f}")
    if row.get("tep_bonus", 0) >= 5:
        reasons.append("your +0.5 TE reception premium materially boosts him")
    if row.get("scarcity_bonus", 0) >= 3:
        reasons.append(f"there is a tier drop behind him at {pos}")
    if row.get("need_bonus", 0) >= 4:
        reasons.append(f"he also fills a meaningful {pos} roster need")
    if p is not None and next_pick is not None:
        if p < 0.2:
            reasons.append(f"he is very unlikely to survive to pick {next_pick}")
        elif p < 0.45:
            reasons.append(f"there is a real chance he is gone before pick {next_pick}")
        elif p > 0.75:
            reasons.append(f"there is a decent chance he survives to pick {next_pick}")
    return "; ".join(reasons) + "."
