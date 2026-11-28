#!/usr/bin/env python3
"""Build transparent player-rating fallbacks from Transfermarkt seasonal stats.

Ratings are position-relative indices derived from appearances, goals, assists,
cards and goalkeeper clean sheets/goals conceded. The source minutes field is
inconsistent, so it is not used. Ratings are not official and never replace FBref.
"""
import bisect
import csv
import json
import math
import re
import unicodedata
import urllib.request
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

PROFILE_URL = "https://raw.githubusercontent.com/salimt/football-datasets/main/datalake/transfermarkt/player_profiles/player_profiles.csv"
PERFORMANCE_URL = "https://media.githubusercontent.com/media/salimt/football-datasets/main/datalake/transfermarkt/player_performances/player_performances.csv"
PROFILE_PATH = Path("/tmp/matchday-player-profiles.csv")
PERFORMANCE_PATH = Path("/tmp/matchday-player-performances.csv")
OUTPUT = Path("data/transfermarkt-player-metrics-2026-27.json")

BAD_CLUBS = {
    "", "retired", "without club", "without a club", "no club", "free agent",
    "unknown", "n/a", "not available", "not found", "none", "-", "--", "---", "—", "–"
}
WOMEN_MARKERS = re.compile(r"(?i)(women|woman|ladies|feminin|femenino|femminile|frauen|wfc)")
YOUTH_MARKERS = re.compile(
    r"(?i)(?:\bU[- ]?(?:15|16|17|18|19|20|21|23)\b|\bunder[- ]?(?:15|16|17|18|19|20|21|23)\b|\b(?:youth|junior|primavera|reserve|reserves|academy|development squad|second team)\b|\bB[- ]?team\b|\b(?:B|II|2)\b$|\b(?:Sevilla\s+Atl[eé]tico|Real\s+Madrid\s+Castilla|Juventus\s+Next\s+Gen|Milan\s+Futuro|Barcelona\s+Atl[eè]tic)\b)"
)


def clean(value):
    return str(value or "").strip()


def norm(value):
    value = unicodedata.normalize("NFKD", clean(value))
    value = "".join(ch for ch in value if not unicodedata.combining(ch))
    return re.sub(r"[^a-z0-9]", "", value.lower())


def parse_number(value):
    s = clean(value)
    if not s or s in {"-", "—", "–", "nan", "None"}:
        return 0.0
    s = s.replace("'", "").replace("’", "").replace(" ", "")
    s = re.sub(r"[^0-9,.\-]", "", s)
    if not s:
        return 0.0
    if "," in s and "." in s:
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    elif "," in s:
        tail = s.rsplit(",", 1)[1]
        s = s.replace(",", ".") if len(tail) in (1, 2) else s.replace(",", "")
    try:
        return float(s)
    except ValueError:
        return 0.0


def season_rank(value):
    parts = re.findall(r"\d{2,4}", clean(value))
    if not parts:
        return 0

    def full_year(part):
        year = int(part)
        if year < 70:
            return 2000 + year
        if year < 100:
            return 1900 + year
        return year

    try:
        start = full_year(parts[0])
        if len(parts) == 1:
            return start * 100
        end = full_year(parts[1])
        if end < start:
            end += 100
        return start * 100 + (end % 100)
    except ValueError:
        return 0


def position_group(main_position, position, sub_position):
    s = (clean(main_position) or clean(position) or clean(sub_position)).lower()
    if not s:
        return None
    if "goal" in s or "keeper" in s or s == "gk":
        return "GK"
    if "mid" in s or s in {"mf", "cm", "dm", "am"}:
        return "MF"
    if "def" in s or "back" in s or s in {"df", "cb", "lb", "rb", "wb"}:
        return "DF"
    if any(x in s for x in ("attack", "forward", "strik", "wing")) or s in {"fw", "st", "cf"}:
        return "FW"
    return None


def download(url, path):
    request = urllib.request.Request(url, headers={"User-Agent": "Matchday-Football-Simulator/1.0"})
    with urllib.request.urlopen(request, timeout=180) as response, path.open("wb") as target:
        while True:
            chunk = response.read(1024 * 1024)
            if not chunk:
                break
            target.write(chunk)


def ensure_file(url, path, minimum_bytes):
    if not path.exists() or path.stat().st_size < minimum_bytes:
        print(f"Downloading {path.name}...", flush=True)
        download(url, path)
    else:
        print(f"Using cached {path.name} ({path.stat().st_size:,} bytes).", flush=True)


def percentile(sorted_values, value):
    if not sorted_values:
        return 0.5
    if len(sorted_values) == 1:
        return 0.5
    return (bisect.bisect_right(sorted_values, value) - 1) / (len(sorted_values) - 1)


def main():
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    ensure_file(PROFILE_URL, PROFILE_PATH, 1_000_000)
    ensure_file(PERFORMANCE_URL, PERFORMANCE_PATH, 10_000_000)

    profiles = {}
    profile_rows = 0
    with PROFILE_PATH.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        fields = set(reader.fieldnames or [])
        if not {"player_id", "player_name"}.issubset(fields):
            raise RuntimeError(f"Unexpected profile schema: {reader.fieldnames}")
        for row in reader:
            profile_rows += 1
            player_id = clean(row.get("player_id"))
            club = clean(row.get("current_club_name") or row.get("Current club") or row.get("current_club"))
            if not player_id or club.lower() in BAD_CLUBS or WOMEN_MARKERS.search(club) or YOUTH_MARKERS.search(club):
                continue
            name = clean(row.get("full_name") or row.get("Full name")) or re.sub(r"\s*\(\d+\)$", "", clean(row.get("player_name"))).strip()
            if not name:
                continue
            group = position_group(
                row.get("main_position") or row.get("player_main_position"),
                row.get("position") or row.get("Position"),
                row.get("sub_position") or row.get("player_sub_position"),
            )
            if not group:
                continue
            aliases = {
                name,
                re.sub(r"\s*\(\d+\)$", "", clean(row.get("player_name"))).strip(),
                clean(row.get("name_in_home_country") or row.get("Name in home country")),
            }
            profiles[player_id] = {
                "name": name,
                "position": group,
                "aliases": [a for a in aliases if a],
            }

    aggregates = defaultdict(lambda: {
        "minutes": 0.0, "appearances": 0.0, "goals": 0.0, "assists": 0.0,
        "yellow": 0.0, "second_yellow": 0.0, "red": 0.0,
        "goals_conceded": 0.0, "clean_sheets": 0.0,
    })
    performance_rows = 0
    skipped_womens = 0
    with PERFORMANCE_PATH.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        required = {"player_id", "season_name", "competition_name", "team_name", "minutes_played"}
        if not reader.fieldnames or not required.issubset(set(reader.fieldnames)):
            raise RuntimeError(f"Unexpected performance schema: {reader.fieldnames}")
        for row in reader:
            performance_rows += 1
            player_id = clean(row.get("player_id"))
            if player_id not in profiles:
                continue
            competition = clean(row.get("competition_name"))
            team = clean(row.get("team_name"))
            if WOMEN_MARKERS.search(competition) or WOMEN_MARKERS.search(team) or YOUTH_MARKERS.search(competition) or YOUTH_MARKERS.search(team):
                skipped_womens += 1
                continue
            season = clean(row.get("season_name") or row.get("season"))
            if not season:
                continue
            key = (player_id, season)
            a = aggregates[key]
            a["minutes"] += parse_number(row.get("minutes_played"))
            a["appearances"] += parse_number(row.get("nb_on_pitch"))
            a["goals"] += parse_number(row.get("goals"))
            a["assists"] += parse_number(row.get("assists"))
            a["yellow"] += parse_number(row.get("yellow_cards"))
            a["second_yellow"] += parse_number(row.get("second_yellow_cards"))
            a["red"] += parse_number(row.get("direct_red_cards"))
            a["goals_conceded"] += parse_number(row.get("goals_conceded"))
            a["clean_sheets"] += parse_number(row.get("clean_sheets"))

    chosen = {}
    for (player_id, season), stats in aggregates.items():
        rank = season_rank(season)
        if rank < 202300 or stats["appearances"] < 10:
            continue
        previous = chosen.get(player_id)
        if previous is None or rank > previous["season_rank"] or (
            rank == previous["season_rank"] and stats["appearances"] > previous["stats"]["appearances"]
        ):
            chosen[player_id] = {"season": season, "season_rank": rank, "stats": stats}

    players = []
    for player_id, item in chosen.items():
        profile = profiles[player_id]
        st = item["stats"]
        appearances = max(st["appearances"], 1.0)
        cards = st["yellow"] + 2 * st["second_yellow"] + 3 * st["red"]
        players.append({
            "player_id": player_id,
            "name": profile["name"],
            "aliases": profile["aliases"],
            "position": profile["position"],
            "season": item["season"],
            "minutes_source_value": st["minutes"],
            "appearances": st["appearances"],
            "goals": st["goals"],
            "assists": st["assists"],
            "goals_per_appearance": st["goals"] / appearances,
            "assists_per_appearance": st["assists"] / appearances,
            "contributions_per_appearance": (st["goals"] + st["assists"]) / appearances,
            "card_rate": cards / appearances,
            "clean_sheet_rate": st["clean_sheets"] / appearances,
            "goals_conceded_per_appearance": st["goals_conceded"] / appearances,
        })

    by_position = defaultdict(list)
    for player in players:
        by_position[player["position"]].append(player)

    rating_candidates = defaultdict(list)
    for position, group in by_position.items():
        fields = {
            "appearances": sorted(p["appearances"] for p in group),
            "goals_per_appearance": sorted(p["goals_per_appearance"] for p in group),
            "assists_per_appearance": sorted(p["assists_per_appearance"] for p in group),
            "contributions_per_appearance": sorted(p["contributions_per_appearance"] for p in group),
            "card_rate": sorted(p["card_rate"] for p in group),
            "clean_sheet_rate": sorted(p["clean_sheet_rate"] for p in group),
            "goals_conceded_per_appearance": sorted(p["goals_conceded_per_appearance"] for p in group),
        }
        for player in group:
            pct = {field: percentile(values, player[field]) for field, values in fields.items()}
            if position == "GK":
                score = (
                    0.50 * pct["clean_sheet_rate"]
                    + 0.25 * (1.0 - pct["goals_conceded_per_appearance"])
                    + 0.25 * pct["appearances"]
                )
            elif position == "DF":
                score = (
                    0.35 * pct["contributions_per_appearance"]
                    + 0.35 * pct["appearances"]
                    + 0.20 * (1.0 - pct["card_rate"])
                    + 0.10 * pct["assists_per_appearance"]
                )
            elif position == "MF":
                score = (
                    0.40 * pct["contributions_per_appearance"]
                    + 0.30 * pct["appearances"]
                    + 0.20 * (1.0 - pct["card_rate"])
                    + 0.10 * pct["assists_per_appearance"]
                )
            else:
                score = (
                    0.60 * pct["goals_per_appearance"]
                    + 0.20 * pct["assists_per_appearance"]
                    + 0.15 * pct["appearances"]
                    + 0.05 * (1.0 - pct["card_rate"])
                )
            raw_rating = 55.0 + 40.0 * score
            reliability = min(1.0, player["appearances"] / 25.0)
            rating = max(45.0, min(97.0, 65.0 + (raw_rating - 65.0) * reliability))
            record = {
                "rating": round(rating, 1),
                "source": "Transfermarkt performance index",
                "season": player["season"],
                "position": position,
                "appearances": int(round(player["appearances"])),
                "goals": int(round(player["goals"])),
                "assists": int(round(player["assists"])),
                "rating_basis": "position-relative per-appearance seasonal performance percentile; appearance-weighted",
            }
            for alias in player["aliases"]:
                alias_key = norm(alias)
                if alias_key:
                    rating_candidates[alias_key].append((player["player_id"], record))

    ratings = {}
    ambiguous_aliases_excluded = 0
    rated_player_ids = set()
    for alias_key, candidates in rating_candidates.items():
        player_ids = {player_id for player_id, _ in candidates}
        if len(player_ids) != 1:
            ambiguous_aliases_excluded += 1
            continue
        player_id = next(iter(player_ids))
        record = max((record for _, record in candidates), key=lambda item: item["appearances"])
        ratings[alias_key] = record
        rated_player_ids.add(player_id)

    season_counts = Counter(player["season"] for player in players)
    coverage = {
        "source": "salimt/football-datasets Transfermarkt player_performances and player_profiles",
        "profile_records": profile_rows,
        "performance_records": performance_rows,
        "players_rated": len(rated_player_ids),
        "aliases": len(ratings),
        "ambiguous_aliases_excluded": ambiguous_aliases_excluded,
        "players_with_performance": len(players),
        "season_counts": dict(season_counts),
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "limitations": [
            "Ratings are derived indices, not official Transfermarkt or FBref ratings.",
            "They use each player's latest available season from 2023 onward with at least 10 appearances.",
            "The source minutes_played values are inconsistent and are excluded from the rating formula.",
            "Only sourced seasonal statistics are used; no missing ratings are invented.",
            "FBref ratings take precedence in Matchday whenever available.",
        ],
    }
    payload = {
        "source": coverage["source"],
        "rating_method": "Position-relative per-appearance seasonal index using goals, assists, appearances, cards and goalkeeper clean sheets/goals conceded; sample-size shrinkage is based on appearances.",
        "coverage": coverage,
        "by_name": ratings,
    }
    OUTPUT.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(
        f"Transfermarkt fallback metrics: {len(players)} players, {len(ratings)} normalized aliases "
        f"from {performance_rows:,} performance rows.",
        flush=True,
    )


if __name__ == "__main__":
    main()
