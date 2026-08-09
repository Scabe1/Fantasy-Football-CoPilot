from __future__ import annotations

from io import StringIO
import re
import unicodedata
import pandas as pd
from pathlib import Path
import requests
from bs4 import BeautifulSoup
from rapidfuzz import fuzz

FP_URL = "https://www.fantasypros.com/nfl/rankings/ppr-cheatsheets.php"
CBS_URL = "https://www.cbssports.com/fantasy/football/rankings/ppr/top200/yearly/"


def normalize_name(name: str) -> str:
    name = unicodedata.normalize("NFKD", str(name)).encode("ascii", "ignore").decode()
    name = name.lower().replace("’", "'")
    name = re.sub(r"\b(jr|sr|ii|iii|iv)\.?\b", "", name)
    name = re.sub(r"[^a-z0-9]+", " ", name).strip()
    return re.sub(r"\s+", " ", name)


def _request(url: str) -> str:
    headers = {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/150 Safari/537.36"
    }
    r = requests.get(url, headers=headers, timeout=18)
    r.raise_for_status()
    return r.text


def load_fantasypros(limit: int = 250) -> pd.DataFrame:
    html = _request(FP_URL)
    soup = BeautifulSoup(html, "lxml")
    rows = []

    # FantasyPros normally renders full player names in its ranking table.
    for tr in soup.select("table tbody tr"):
        txt = " ".join(tr.stripped_strings)
        name_el = tr.select_one("a.player-name") or tr.select_one(".player-name")
        if not name_el:
            continue
        name = name_el.get_text(" ", strip=True)
        rank_el = tr.select_one(".rank-cell")
        rank_match = re.search(r"^\s*(\d+)\b", (rank_el.get_text(" ", strip=True) if rank_el else txt))
        if not rank_match:
            continue
        rank = int(rank_match.group(1))
        if rank > limit:
            continue

        # Look for explicit position/team in data attrs or visible text.
        position = None
        for attr in ("data-position", "data-pos"):
            if tr.has_attr(attr):
                position = tr.get(attr)
                break
        if not position:
            m = re.search(r"\b(QB|RB|WR|TE|K|DST)\b", txt)
            position = m.group(1) if m else ""

        adp = None
        # ADP is commonly the last numeric cell in the public ECR table.
        cells = [c.get_text(" ", strip=True) for c in tr.select("td")]
        numeric = []
        for c in cells:
            m = re.fullmatch(r"[-+]?\d+(?:\.\d+)?", c.replace(",", ""))
            if m:
                numeric.append(float(c))
        if numeric:
            candidates = [x for x in numeric if 0 < x <= 400 and abs(x - rank) > 0.01]
            adp = candidates[-1] if candidates else None

        rows.append({"player_name": name, "position": position, "fp_rank": rank, "adp": adp})

    if not rows:
        # Table fallback for markup changes.
        for table in pd.read_html(StringIO(html)):
            cols = [str(c) for c in table.columns]
            if not any("Player" in c for c in cols):
                continue
            pcol = next(c for c in table.columns if "Player" in str(c))
            rcol = next((c for c in table.columns if str(c).lower() in {"rank", "rk"}), table.columns[0])
            acol = next((c for c in table.columns if "ADP" in str(c)), None)
            for _, row in table.head(limit).iterrows():
                raw = str(row[pcol])
                pos = re.search(r"\b(QB|RB|WR|TE|K|DST)\b", raw)
                name = re.sub(r"\s*\((QB|RB|WR|TE|K|DST).*?\)\s*", "", raw).strip()
                try:
                    rank = int(float(row[rcol]))
                except Exception:
                    continue
                adp = pd.to_numeric(row[acol], errors="coerce") if acol is not None else None
                rows.append({"player_name": name, "position": pos.group(1) if pos else "", "fp_rank": rank, "adp": adp})
            if rows:
                break

    df = pd.DataFrame(rows).drop_duplicates(subset=["player_name", "position"]).sort_values("fp_rank")
    if df.empty:
        raise RuntimeError("FantasyPros rankings could not be parsed. Use the CSV upload fallback in the app.")
    return df.head(limit).reset_index(drop=True)


def _slug_to_name(href: str) -> str | None:
    # CBS player URLs usually end in /full-player-name/.
    parts = [p for p in href.split("/") if p]
    if not parts:
        return None
    slug = parts[-1]
    if not slug or slug.isdigit() or "rankings" in slug:
        return None
    words = slug.replace("-jr", " jr").replace("-ii", " ii").split("-")
    return " ".join(w.capitalize() for w in words if w)


def load_cbs(limit: int = 250) -> pd.DataFrame:
    html = _request(CBS_URL)
    soup = BeautifulSoup(html, "lxml")
    rows = []

    # Find the consensus section and walk the visible ranking rows.
    # We intentionally keep this permissive because CBS changes CSS classes often.
    for a in soup.find_all("a", href=True):
        text = a.get_text(" ", strip=True)
        if not re.match(r"^[A-Z]\.\s+", text):
            continue
        parent = a.find_parent(["tr", "li", "div"])
        block = " ".join(parent.stripped_strings) if parent else text
        pos_m = re.search(r"\b(QB|RB|WR|TE|K|DST)\b", block)
        if not pos_m:
            continue
        full = _slug_to_name(a["href"]) or text
        # Rank is usually the first small integer in the row/container.
        ints = [int(x) for x in re.findall(r"\b(\d{1,3})\b", block)]
        rank = next((x for x in ints if 1 <= x <= 300), None)
        if rank is None or rank > limit:
            continue
        rows.append({"player_name": full, "position": pos_m.group(1), "cbs_rank": rank})

    df = pd.DataFrame(rows)
    if df.empty:
        raise RuntimeError("CBS rankings could not be parsed.")
    df = df.sort_values("cbs_rank").drop_duplicates(subset=["cbs_rank"]).head(limit)
    return df.reset_index(drop=True)


def build_consensus(limit: int = 220) -> tuple[pd.DataFrame, list[str]]:
    sources = []
    frames = []
    try:
        fp = load_fantasypros(limit)
        frames.append(("FantasyPros", fp))
        sources.append("FantasyPros PPR ECR")
    except Exception:
        pass

    try:
        cbs = load_cbs(limit)
        frames.append(("CBS", cbs))
        sources.append("CBS PPR Top 200")
    except Exception:
        pass

    if not frames:
        raise RuntimeError("Automatic ranking refresh failed. Upload a CSV with player_name, position, rank, and optional adp.")

    # Start with FantasyPros when available because full names + ECR/ADP are strongest for joining.
    base_name, base = frames[0]
    out = base.copy()
    out["norm"] = out["player_name"].map(normalize_name)

    for name, df in frames[1:]:
        other = df.copy()
        other["norm"] = other["player_name"].map(normalize_name)
        rank_col = "cbs_rank" if "cbs_rank" in other.columns else "fp_rank"
        # Exact normalized merge first.
        mapping = dict(zip(other["norm"], other[rank_col]))
        out[rank_col] = out["norm"].map(mapping)

        # Fuzzy surname fallback for any misses.
        miss = out[rank_col].isna()
        other_records = other.to_dict("records")
        for idx in out[miss].index:
            candidate = out.at[idx, "norm"]
            pos = out.at[idx, "position"]
            same_pos = [r for r in other_records if not pos or r.get("position") == pos]
            if not same_pos:
                continue
            best = max(same_pos, key=lambda r: fuzz.ratio(candidate, r["norm"]))
            if fuzz.ratio(candidate, best["norm"]) >= 87:
                out.at[idx, rank_col] = best[rank_col]

    rank_cols = [c for c in ["fp_rank", "cbs_rank"] if c in out.columns]
    out["consensus_rank"] = out[rank_cols].mean(axis=1, skipna=True)
    out["source_count"] = out[rank_cols].notna().sum(axis=1)
    out = out.sort_values(["consensus_rank", "fp_rank" if "fp_rank" in out.columns else rank_cols[0]])
    return out.head(limit).drop(columns=["norm"]).reset_index(drop=True), sources



def load_seed_rankings() -> pd.DataFrame:
    path = Path(__file__).resolve().parent / "data" / "cbs_ppr_top150_2026-08-09.csv"
    df = pd.read_csv(path)
    return pd.DataFrame({
        "player_name": df["player_name"].astype(str),
        "position": df["position"].astype(str).str.upper(),
        "consensus_rank": pd.to_numeric(df["rank"], errors="coerce"),
        "adp": pd.to_numeric(df.get("adp"), errors="coerce"),
        "source_count": 1,
    }).dropna(subset=["consensus_rank"]).sort_values("consensus_rank").reset_index(drop=True)


def load_uploaded_csv(file) -> pd.DataFrame:
    df = pd.read_csv(file)
    rename = {c.lower().strip(): c for c in df.columns}
    p = rename.get("player_name") or rename.get("player") or rename.get("name")
    pos = rename.get("position") or rename.get("pos")
    rank = rename.get("rank") or rename.get("consensus_rank") or rename.get("ecr")
    adp = rename.get("adp")
    if not (p and pos and rank):
        raise ValueError("CSV needs player_name (or player/name), position (or pos), and rank (or ECR). ADP is optional.")
    out = pd.DataFrame({
        "player_name": df[p].astype(str),
        "position": df[pos].astype(str).str.upper(),
        "consensus_rank": pd.to_numeric(df[rank], errors="coerce"),
        "adp": pd.to_numeric(df[adp], errors="coerce") if adp else pd.NA,
        "source_count": 1,
    })
    return out.dropna(subset=["consensus_rank"]).sort_values("consensus_rank").reset_index(drop=True)
