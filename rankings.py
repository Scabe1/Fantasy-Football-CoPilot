from __future__ import annotations

from pathlib import Path
import re
import unicodedata
import pandas as pd

DATA_DIR = Path(__file__).resolve().parent / "data"
CONSENSUS_FILE = DATA_DIR / "consensus_sources_2026-08-15.csv"
FP_FILE = DATA_DIR / "fantasypros_export_2026-08-09.csv"


def normalize_name(name: str) -> str:
    s = unicodedata.normalize("NFKD", str(name)).encode("ascii", "ignore").decode().lower()
    s = s.replace("'", "").replace("’", "")
    s = re.sub(r"\b(jr|sr|ii|iii|iv)\.?\b", "", s)
    s = re.sub(r"[^a-z0-9]+", " ", s).strip()
    return re.sub(r"\s+", " ", s)


def _clean_position(series: pd.Series) -> pd.Series:
    return series.astype(str).str.upper().str.extract(r"(QB|RB|WR|TE|K|DST)", expand=False)


def load_seed_rankings() -> pd.DataFrame:
    """Draft-day board built only from the user's current FantasyPros + Flock exports."""
    if CONSENSUS_FILE.exists():
        df = pd.read_csv(CONSENSUS_FILE)
        df["position"] = _clean_position(df["position"])
        for c in ["flock_rank", "fp_rank", "fp_tier", "fp_adp", "fp_adp_fallback", "consensus_rank"]:
            if c in df.columns:
                df[c] = pd.to_numeric(df[c], errors="coerce")
        # FantasyPros ADP is only a fallback. Sleeper's native rank remains the live market signal.
        if "fp_adp" in df.columns:
            df["adp"] = df["fp_adp"]
        else:
            df["adp"] = df.get("fp_adp_fallback")
        return df.dropna(subset=["player_name", "position", "consensus_rank"]).sort_values("consensus_rank").reset_index(drop=True)

    df = pd.read_csv(FP_FILE)
    df["position"] = _clean_position(df["position"])
    df["consensus_rank"] = pd.to_numeric(df["rank"], errors="coerce")
    df["fp_rank"] = df["consensus_rank"]
    df["adp"] = pd.to_numeric(df.get("adp"), errors="coerce")
    df["source_count"] = 1
    return df.dropna(subset=["player_name", "position", "consensus_rank"]).sort_values("consensus_rank").reset_index(drop=True)


def build_consensus(limit: int = 260) -> tuple[pd.DataFrame, list[str]]:
    df = load_seed_rankings().head(limit).copy()
    sources = []
    if "fp_rank" in df.columns and df["fp_rank"].notna().any():
        sources.append("FantasyPros PPR — Aug 15")
    if "flock_rank" in df.columns and df["flock_rank"].notna().any():
        sources.append("Flock Fantasy redraft — Aug 15")
    return df, sources or ["Audited local rankings"]


def load_uploaded_csv(file) -> pd.DataFrame:
    df = pd.read_csv(file)
    cols = {c.lower().strip(): c for c in df.columns}
    p = cols.get("player_name") or cols.get("player") or cols.get("name") or cols.get("player name")
    pos = cols.get("position") or cols.get("pos")
    rank = cols.get("rank") or cols.get("consensus_rank") or cols.get("ecr") or cols.get("rk") or cols.get("expert rank")
    adp = cols.get("adp")
    team = cols.get("team")
    if not (p and pos and rank):
        raise ValueError("CSV needs full player name, position, and rank/ECR. ADP and team are optional.")
    out = pd.DataFrame({
        "player_name": df[p].astype(str),
        "position": _clean_position(df[pos]),
        "consensus_rank": pd.to_numeric(df[rank], errors="coerce"),
        "adp": pd.to_numeric(df[adp], errors="coerce") if adp else pd.NA,
        "source_team": df[team].astype(str) if team else "",
        "source_count": 1,
    })
    return out.dropna(subset=["player_name", "position", "consensus_rank"]).sort_values("consensus_rank").reset_index(drop=True)
