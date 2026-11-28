#!/usr/bin/env python3
"""Build current-club fallback squads from the published Transfermarkt profile export.

These are player-to-club profile associations, not official matchday squad lists.
OpenFootballBase season snapshots always take precedence in Matchday.
"""
import csv
import json
import re
import urllib.request
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

PROFILE_URL = "https://raw.githubusercontent.com/salimt/football-datasets/main/datalake/transfermarkt/player_profiles/player_profiles.csv"
DATA = Path("data")
SQUADS_OUT = DATA / "transfermarkt-club-squads-2026-27.json"
DIRECTORY_OUT = DATA / "transfermarkt-club-directory.json"
MIN_PLAYERS = 1

BAD_CLUBS = {
    "retired", "without club", "without a club", "no club",
    "free agent", "unknown", "n/a", "not available", "not found",
    "none", "-", "--", "---", "—", "–",
    "athletic club"
}
YOUTH_MARKERS = re.compile(
    r"(?i)(?:\bU[- ]?(?:15|16|17|18|19|20|21|23)\b|\bunder[- ]?(?:15|16|17|18|19|20|21|23)\b|\b(?:youth|junior|primavera|reserve|reserves|academy|development squad|second team)\b|\bB[- ]?team\b|\b(?:B|II|2)\b$|\b(?:Sevilla\s+Atl[eé]tico|Real\s+Madrid\s+Castilla|Juventus\s+Next\s+Gen|Milan\s+Futuro|Barcelona\s+Atl[eè]tic)\b)"
)
WOMEN_MARKERS = re.compile(r"(?i)(women|woman|ladies|feminin|feminino|femminile|frauen|wfc)")


def clean(value):
    return str(value or "").strip()


def pos_group(main_position, position, sub_position):
    value = clean(main_position) or clean(position) or clean(sub_position)
    s = value.lower()
    if not s:
        return None
    if "goal" in s or "keeper" in s or s == "gk":
        return "GK"
    if "mid" in s or s in {"mf", "cm", "dm", "am"}:
        return "MF"
    if "def" in s or "back" in s or s in {"df", "cb", "lb", "rb", "wb"}:
        return "DF"
    if any(term in s for term in ("attack", "forward", "strik", "wing")) or s in {"fw", "st", "cf"}:
        return "FW"
    return None


def clean_player_name(name, full_name):
    full = clean(full_name)
    if full:
        return full
    raw = clean(name)
    return re.sub(r"\s*\(\d+\)$", "", raw).strip()


def download_profiles(path):
    request = urllib.request.Request(
        PROFILE_URL,
        headers={"User-Agent": "Matchday-Football-Simulator/1.0 (public dataset processing)"},
    )
    with urllib.request.urlopen(request, timeout=90) as response, open(path, "wb") as target:
        target.write(response.read())


def main():
    DATA.mkdir(parents=True, exist_ok=True)
    source_path = Path("/tmp/matchday-player-profiles.csv")
    if not source_path.exists() or source_path.stat().st_size < 1_000_000:
        print("Downloading Transfermarkt player profile export...", flush=True)
        download_profiles(source_path)

    clubs = defaultdict(dict)
    profile_rows = 0
    skipped = Counter()
    with source_path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        fields = set(reader.fieldnames or [])
        name_col = next((name for name in ("player_name", "Player", "Name") if name in fields), None)
        club_col = next((name for name in ("current_club_name", "Current club", "current_club") if name in fields), None)
        full_name_col = next((name for name in ("full_name", "Full name") if name in fields), None)
        main_position_col = next((name for name in ("main_position", "player_main_position") if name in fields), None)
        position_col = next((name for name in ("position", "Position") if name in fields), None)
        sub_position_col = next((name for name in ("sub_position", "player_sub_position") if name in fields), None)
        player_id_col = next((name for name in ("player_id", "Player ID") if name in fields), None)
        if not name_col or not club_col or not (main_position_col or position_col or sub_position_col):
            raise RuntimeError(f"Unexpected player profile schema: {reader.fieldnames}")
        for row in reader:
            profile_rows += 1
            club = clean(row.get(club_col))
            if not club or club.lower() in BAD_CLUBS:
                skipped["no_current_club"] += 1
                continue
            if YOUTH_MARKERS.search(club) or WOMEN_MARKERS.search(club):
                skipped["non_senior_or_womens_team"] += 1
                continue
            name = clean_player_name(row.get(name_col), row.get(full_name_col) if full_name_col else None)
            if not name:
                skipped["no_player_name"] += 1
                continue
            position = pos_group(
                row.get(main_position_col) if main_position_col else None,
                row.get(position_col) if position_col else None,
                row.get(sub_position_col) if sub_position_col else None,
            )
            # Keep every named player even when the source has no recognised position.
            # Missing positions remain null; the simulator must not invent one.
            player_id = clean(row.get(player_id_col)) if player_id_col else ""
            key = player_id or (name.casefold() + "|" + position)
            clubs[club][key] = {
                "name": name,
                "position": position,
                "source": "Transfermarkt player profile snapshot",
                "player_id": player_id or None,
            }

    position_order = {"GK": 0, "DF": 1, "MF": 2, "FW": 3}
    output_clubs = {}
    for club, by_id in clubs.items():
        players = list(by_id.values())
        if len(players) < MIN_PLAYERS:
            continue
        players.sort(key=lambda player: (
            position_order.get(player["position"], 9),
            player["name"].casefold(),
        ))
        output_clubs[club] = players

    total_players = sum(len(players) for players in output_clubs.values())
    coverage = {
        "source": "salimt/football-datasets Transfermarkt player_profiles export",
        "profile_records_read": profile_rows,
        "clubs_with_11_plus_players": len(output_clubs),
        "players_in_fallback_squads": total_players,
        "minimum_players_per_club": MIN_PLAYERS,
        "maximum_players_per_club": None,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "limitations": [
            "Current-club profile associations, not official matchday squad lists.",
            "Source snapshot dates vary by player and are not supplied consistently.",
            "OpenFootballBase season-specific squads take precedence.",
            "No player ability ratings are invented from profile data.",
        "No arbitrary 30-player cap is applied; every eligible named player in the source export is retained.",
        ],
        "skipped_records": dict(skipped),
    }
    squad_payload = {
        "season": "2026/27",
        "source": coverage["source"],
        "note": "Transfermarkt current-club profile associations; not confirmed matchday squads.",
        "coverage": coverage,
        "clubs": output_clubs,
    }
    directory_payload = {
        "source": coverage["source"],
        "coverage": coverage,
        "clubs": [
            {"name": club, "type": "club", "source": "Transfermarkt player profile snapshot"}
            for club in sorted(output_clubs, key=str.casefold)
        ],
    }
    SQUADS_OUT.write_text(json.dumps(squad_payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    DIRECTORY_OUT.write_text(json.dumps(directory_payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(
        f"Transfermarkt fallback: {len(output_clubs)} clubs, {total_players} player records "
        f"from {profile_rows} profiles.",
        flush=True,
    )


if __name__ == "__main__":
    main()
