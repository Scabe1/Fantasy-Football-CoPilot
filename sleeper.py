from __future__ import annotations

from dataclasses import dataclass
from typing import Any
import requests

BASE = "https://api.sleeper.app/v1"


class SleeperError(RuntimeError):
    pass


def _get(path: str, timeout: int = 12) -> Any:
    url = f"{BASE}{path}"
    r = requests.get(url, timeout=timeout, headers={"User-Agent": "Gabriel-Draft-Copilot/1.0"})
    if not r.ok:
        raise SleeperError(f"Sleeper request failed ({r.status_code}): {url}")
    return r.json()


def get_user(username: str) -> dict:
    user = _get(f"/user/{username}")
    if not user:
        raise SleeperError(f"Sleeper user '{username}' was not found.")
    return user


def get_leagues(user_id: str, season: str = "2026") -> list[dict]:
    return _get(f"/user/{user_id}/leagues/nfl/{season}")


def find_league(username: str, league_name: str, season: str = "2026") -> tuple[dict, dict]:
    user = get_user(username)
    leagues = get_leagues(user["user_id"], season)
    exact = [x for x in leagues if x.get("name", "").strip().lower() == league_name.strip().lower()]
    if exact:
        return user, exact[0]
    partial = [x for x in leagues if league_name.lower() in x.get("name", "").lower()]
    if partial:
        return user, partial[0]
    names = ", ".join(sorted(x.get("name", "Unnamed") for x in leagues)) or "none"
    raise SleeperError(f"Could not find league '{league_name}'. 2026 leagues found: {names}")


def get_drafts(league_id: str) -> list[dict]:
    return _get(f"/league/{league_id}/drafts")


def choose_draft(league_id: str) -> dict:
    drafts = get_drafts(league_id)
    if not drafts:
        raise SleeperError("No draft was found for this league.")
    priority = {"drafting": 0, "pre_draft": 1, "complete": 2}
    drafts = sorted(drafts, key=lambda d: (priority.get(d.get("status"), 9), -int(d.get("created") or 0)))
    return drafts[0]


def get_draft(draft_id: str) -> dict:
    return _get(f"/draft/{draft_id}")


def get_picks(draft_id: str) -> list[dict]:
    return _get(f"/draft/{draft_id}/picks")


def get_traded_picks(draft_id: str) -> list[dict]:
    return _get(f"/draft/{draft_id}/traded_picks")


def get_all_players() -> dict[str, dict]:
    return _get("/players/nfl", timeout=30)


def get_league_users(league_id: str) -> list[dict]:
    return _get(f"/league/{league_id}/users")


def get_rosters(league_id: str) -> list[dict]:
    return _get(f"/league/{league_id}/rosters")


def user_roster_id(league_id: str, user_id: str) -> int | None:
    for roster in get_rosters(league_id):
        if str(roster.get("owner_id")) == str(user_id):
            return int(roster["roster_id"])
        if str(user_id) in [str(x) for x in roster.get("co_owners", []) or []]:
            return int(roster["roster_id"])
    return None


def draft_slot_for_user(draft: dict, user_id: str) -> int | None:
    order = draft.get("draft_order") or {}
    slot = order.get(str(user_id))
    return int(slot) if slot is not None else None


def current_pick_number(picks: list[dict]) -> int:
    return len(picks) + 1


def snake_pick_numbers(slot: int, teams: int, rounds: int) -> list[int]:
    out = []
    for rnd in range(1, rounds + 1):
        if rnd % 2 == 1:
            pick = (rnd - 1) * teams + slot
        else:
            pick = rnd * teams - slot + 1
        out.append(pick)
    return out


def next_user_pick(slot: int, teams: int, rounds: int, already_made: int) -> int | None:
    for p in snake_pick_numbers(slot, teams, rounds):
        if p >= already_made + 1:
            return p
    return None


def picked_player_ids(picks: list[dict]) -> set[str]:
    return {str(p.get("player_id")) for p in picks if p.get("player_id")}


def picked_names(picks: list[dict]) -> set[str]:
    names = set()
    for p in picks:
        md = p.get("metadata") or {}
        full = " ".join(x for x in [md.get("first_name"), md.get("last_name")] if x).strip()
        if full:
            names.add(full.lower())
    return names


def roster_from_picks(picks: list[dict], user_id: str, roster_id: int | None = None) -> list[dict]:
    mine = []
    for p in picks:
        if str(p.get("picked_by")) == str(user_id) or (roster_id is not None and str(p.get("roster_id")) == str(roster_id)):
            mine.append(p)
    return mine
