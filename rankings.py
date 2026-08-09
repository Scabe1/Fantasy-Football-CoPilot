from __future__ import annotations

from pathlib import Path
import re
import unicodedata
import pandas as pd

DATA_DIR = Path(__file__).resolve().parent / "data"
CONSENSUS_FILE = DATA_DIR / "consensus_sources_2026-08-09.csv"
FP_FILE = DATA_DIR / "fantasypros_export_2026-08-09.csv"


def normalize_name(name: str) -> str:
    """Normalize full names without collapsing different first names to initials."""
    s = unicodedata.normalize("NFKD", str(name)).encode("ascii", "ignore").decode().lower()
    # Preserve the letters around apostrophes: De'Von -> devon, Wan'Dale -> wandale.
    s = s.replace("'", "").replace("’", "")
    s = re.sub(r"\b(jr|sr|ii|iii|iv)\.?\b", "", s)
    s = re.sub(r"[^a-z0-9]+", " ", s).strip()
    return re.sub(r"\s+", " ", s)


def _clean_position(series: pd.Series) -> pd.Series:
    return series.astype(str).str.upper().str.extract(r"(QB|RB|WR|TE|K|DST)", expand=False)


def load_seed_rankings() -> pd.DataFrame:
    """Reliable audited fallback built from the user's FantasyPros + Flock exports."""
    if CONSENSUS_FILE.exists():
        df = pd.read_csv(CONSENSUS_FILE)
        df["position"] = _clean_position(df["position"])
        for c in ["flock_rank", "fp_rank", "fp_tier", "fp_adp_fallback", "consensus_rank"]:
            if c in df.columns:
                df[c] = pd.to_numeric(df[c], errors="coerce")
        # This is reconstructed from the FantasyPros export's ECR-vs-ADP field.
        # It is useful as a fallback market estimate but is not labeled as live Sleeper ADP.
        df["adp"] = df.get("fp_adp_fallback")
        df["source_count"] = df[[c for c in ["flock_rank", "fp_rank"] if c in df.columns]].notna().sum(axis=1)
        return df.dropna(subset=["player_name", "position", "consensus_rank"]).sort_values("consensus_rank").reset_index(drop=True)

    df = pd.read_csv(FP_FILE)
    df["position"] = _clean_position(df["position"])
    df["consensus_rank"] = pd.to_numeric(df["rank"], errors="coerce")
    df["fp_rank"] = df["consensus_rank"]
    df["adp"] = pd.to_numeric(df.get("adp"), errors="coerce")
    df["source_count"] = 1
    return df.dropna(subset=["player_name", "position", "consensus_rank"]).sort_values("consensus_rank").reset_index(drop=True)


def build_consensus(limit: int = 220) -> tuple[pd.DataFrame, list[str]]:
    """Load the audited multi-source board.

    We deliberately prefer a stable local snapshot to fragile HTML scraping during a live draft.
    Live API/ADP sources can be layered onto these source-specific columns without changing player identity.
    """
    df = load_seed_rankings().head(limit).copy()
    sources = []
    if "fp_rank" in df.columns and df["fp_rank"].notna().any():
        sources.append("FantasyPros 2026 PPR export")
    if "flock_rank" in df.columns and df["flock_rank"].notna().any():
        sources.append("Flock Fantasy redraft")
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
