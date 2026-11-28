#!/usr/bin/env python3
"""Build source-backed Matchday player ratings and recent-form indices.

Ratings are a transparent, position-adjusted index derived from FBref season
statistics. They are not official EA/FIFA ratings. Player identities are
cross-referenced against the public Reep register; ambiguous names are omitted.
No missing player is assigned a made-up rating.
"""
from __future__ import annotations

import json
import math
import pathlib
import re
import sys
import time
import unicodedata
import urllib.request
from collections import defaultdict
from datetime import datetime, timezone

import pandas as pd
import tls_client
from bs4 import BeautifulSoup, Comment
import soccerdata as sd
from soccerdata import _config as soccerdata_config

ROOT = pathlib.Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "player-metrics-2026-27.json"
CACHE = pathlib.Path("/tmp/matchday-fbref-cache")
CACHE.mkdir(parents=True, exist_ok=True)
REEP_DIR = pathlib.Path("/tmp/matchday-reep")
REEP_DIR.mkdir(parents=True, exist_ok=True)
SEASON_END_YEAR = 2026
SEASON_LABEL = "2026/27"

REEP_FILES = {
    "entities": "https://www.reep.football/downloads/csv/entities",
    "provider_aliases": "https://www.reep.football/downloads/csv/provider_aliases",
    "redirects": "https://www.reep.football/downloads/csv/redirects",
}

LEAGUE_PATTERNS = [
    "Big 5 European Leagues Combined",
    "Premier League", "Championship", "League One", "League Two", "National League",
    "Segunda División", "2. Bundesliga", "Serie B", "Ligue 2",
    "Eredivisie", "Primeira Liga", "Premiership",
    "Major League Soccer", "Brasileirão", "Primera División",
    "Saudi Pro League", "J1 League", "Liga MX",
    "First Division A", "Süper Lig", "Super Lig",
    "K League 1", "Chinese Super League", "A-League",
    "Singapore Premier League", "Malaysia Super League",
    "Egyptian Premier League", "South African Premiership",
    "Champions League", "Europa League", "Conference League",
    "Copa América", "Africa Cup of Nations", "Asian Cup",
    "Gold Cup", "Nations League",
]

def norm(value: object) -> str:
    value = unicodedata.normalize("NFKD", str(value or ""))
    value = "".join(ch for ch in value if not unicodedata.combining(ch))
    return re.sub(r"[^a-z0-9]", "", value.lower())

def download(url: str, target: pathlib.Path) -> None:
    if target.exists() and target.stat().st_size > 1024:
        return
    print(f"Downloading {target.name} ...", flush=True)
    request = urllib.request.Request(
        url, headers={"User-Agent": "MatchdayFootballSimulator/1.0"}
    )
    with urllib.request.urlopen(request, timeout=180) as response, target.open("wb") as out:
        while True:
            block = response.read(1024 * 1024)
            if not block:
                break
            out.write(block)

def resolve_reep_aliases():
    for name, url in REEP_FILES.items():
        download(url, REEP_DIR / f"{name}.csv.gz")

    entities = pd.read_csv(
        REEP_DIR / "entities.csv.gz",
        compression="gzip",
        usecols=["reep_id", "entity_type", "canonical_name"],
        dtype=str,
    )
    aliases = pd.read_csv(
        REEP_DIR / "provider_aliases.csv.gz",
        compression="gzip",
        usecols=["reep_id", "alias"],
        dtype=str,
    )
    redirects = pd.read_csv(
        REEP_DIR / "redirects.csv.gz",
        compression="gzip",
        usecols=["from_id", "to_id"],
        dtype=str,
    )
    redirect_map = dict(zip(redirects["from_id"], redirects["to_id"]))

    def resolved(value):
        seen = set()
        while value in redirect_map and value not in seen:
            seen.add(value)
            value = redirect_map[value]
        return value

    players = entities[entities["entity_type"].eq("player")].copy()
    players["resolved_id"] = players["reep_id"].map(resolved)
    canonical = {}
    names_by_id = defaultdict(set)
    for row in players.itertuples(index=False):
        rid = row.resolved_id
        canonical.setdefault(rid, row.canonical_name)
        if row.canonical_name:
            names_by_id[rid].add(row.canonical_name)

    aliases["resolved_id"] = aliases["reep_id"].map(resolved)
    player_ids = set(canonical)
    for row in aliases.itertuples(index=False):
        if row.resolved_id in player_ids and row.alias:
            names_by_id[row.resolved_id].add(row.alias)

    alias_to_ids = defaultdict(set)
    for rid, names in names_by_id.items():
        for name in names:
            key = norm(name)
            if key:
                alias_to_ids[key].add(rid)

    unique_aliases = {
        alias: next(iter(ids))
        for alias, ids in alias_to_ids.items()
        if len(ids) == 1
    }
    ambiguous = {alias for alias, ids in alias_to_ids.items() if len(ids) > 1}
    print(
        f"Reep: {len(canonical):,} player identities, "
        f"{len(unique_aliases):,} unique name aliases, "
        f"{len(ambiguous):,} ambiguous aliases excluded.",
        flush=True,
    )
    return canonical, names_by_id, unique_aliases

def flat_frame(frame: pd.DataFrame) -> pd.DataFrame:
    if frame is None or frame.empty:
        return pd.DataFrame()
    result = frame.reset_index()
    flattened = []
    for col in result.columns:
        if isinstance(col, tuple):
            parts = [
                str(part).strip()
                for part in col
                if str(part).strip() and not str(part).startswith("Unnamed:")
            ]
            flattened.append(" ".join(parts))
        else:
            flattened.append(str(col))
    result.columns = flattened
    return result

def find_column(columns, *candidates):
    normalized = {norm(c): c for c in columns}
    for candidate in candidates:
        key = norm(candidate)
        if key in normalized:
            return normalized[key]
    for candidate in candidates:
        key = norm(candidate)
        if not key:
            continue
        for normalized_name, original in normalized.items():
            if normalized_name.endswith(key):
                return original
    return None

def number(row, *candidates, default=0.0):
    col = find_column(row.index, *candidates)
    if col is None:
        return default
    value = row[col]
    try:
        if pd.isna(value):
            return default
        if isinstance(value, str):
            value = value.replace("%", "").replace(",", "").strip()
            if value in {"", "-", "—", "N/A"}:
                return default
        return float(value)
    except (TypeError, ValueError):
        return default

def player_name(row):
    col = find_column(row.index, "player", "player name", "name")
    return str(row[col]).strip() if col is not None and pd.notna(row[col]) else ""

def position_group(value):
    value = str(value or "").upper()
    if "GK" in value or "KEEP" in value:
        return "GK"
    if any(token in value for token in ("DF", "CB", "LB", "RB", "WB", "DEF")):
        return "DF"
    if any(token in value for token in ("FW", "ST", "W", "ATT")):
        return "FW"
    return "MF"

def discover_fbref_leagues():
    """Extend soccerdata's small built-in league map from FBref's live competitions index."""
    try:
        session = tls_client.Session(
            client_identifier="chrome_150",
            random_tls_extension_order=True,
        )
        response = session.get("https://fbref.com/en/comps/", timeout_seconds=40)
        if response.status_code != 200:
            raise RuntimeError(f"FBref competitions index returned HTTP {response.status_code}")
        (CACHE / "leagues.html").write_bytes(response.content)
        soup = BeautifulSoup(response.text, "lxml")
        competition_tables = list(soup.select('table[id^="comps"]'))
        for comment in soup.find_all(string=lambda value: isinstance(value, Comment)):
            if "league_name" in str(comment) and "<table" in str(comment):
                competition_tables.extend(
                    BeautifulSoup(str(comment), "lxml").select('table[id^="comps"]')
                )
        existing_sources = {
            str(value.get("FBref", "")).strip()
            for value in soccerdata_config.LEAGUE_DICT.values()
        }
        added = 0
        for table in competition_tables:
            for row in table.select("tbody tr"):
                anchor = row.select_one('th[data-stat="league_name"] a')
                if not anchor:
                    continue
                source_name = anchor.get_text(" ", strip=True)
                href = anchor.get("href", "")
                match = re.search(r"/comps/(\d+)/", href)
                if not source_name or not match or source_name in existing_sources:
                    continue
                lower = source_name.lower()
                if any(term in lower for term in ("women", "u17", "u-17", "u18", "u-18",
                                                   "u19", "u-19", "u20", "u-20",
                                                   "u21", "u-21", "u23", "u-23",
                                                   "youth", "reserve", "academy")):
                    continue
                last_cell = row.select_one('[data-stat="last_season"]')
                last_season = last_cell.get_text(" ", strip=True) if last_cell else ""
                if not last_season:
                    continue
                season_code = (
                    "multi-year"
                    if re.search(r"\d{4}[-/]\d{2,4}", last_season)
                    else "single-year"
                )
                canonical = f"FBref-{match.group(1)}-{norm(source_name)}"
                soccerdata_config.LEAGUE_DICT[canonical] = {
                    "FBref": source_name,
                    "season_code": season_code,
                }
                existing_sources.add(source_name)
                added += 1
        if hasattr(sd.FBref, "_all_leagues_dict"):
            delattr(sd.FBref, "_all_leagues_dict")
        print(f"FBref live competition index: added {added} competitions.", flush=True)
        try:
            session.close()
        except Exception:
            pass
        time.sleep(7)
    except Exception as exc:
        print(f"FBref live competition discovery unavailable: {type(exc).__name__}: {exc}", flush=True)


def select_leagues():
    available = list(sd.FBref._all_leagues().keys())
    chosen = []
    for pattern in LEAGUE_PATTERNS:
        matches = [name for name in available if pattern.lower() in name.lower()]
        for name in matches:
            if name not in chosen:
                chosen.append(name)
    if not chosen:
        raise RuntimeError("FBref returned no supported competitions.")
    league_map = sd.FBref._all_leagues()
    if "Big 5 European Leagues Combined" in chosen:
        big_five_sources = {"Premier League", "La Liga", "Bundesliga", "Serie A", "Ligue 1"}
        chosen = [
            name for name in chosen
            if name == "Big 5 European Leagues Combined"
            or league_map.get(name) not in big_five_sources
        ]
    return chosen[:40]

def read_table(reader, stat_type):
    try:
        frame = reader.read_player_season_stats(stat_type=stat_type)
        return flat_frame(frame)
    except Exception as exc:
        print(f"  {stat_type}: unavailable ({type(exc).__name__}: {exc})", flush=True)
        return pd.DataFrame()

def add_stat_rows(records, frame, stat_type, alias_to_id):
    if frame.empty:
        return
    player_col = find_column(frame.columns, "player")
    team_col = find_column(frame.columns, "team")
    row_groups = []
    if player_col is not None:
        for _, group in frame.groupby(player_col, dropna=False, sort=False):
            if team_col is not None:
                aggregate = group[group[team_col].astype(str).str.fullmatch(r"\s*\d+\s+Teams\s*", case=False)]
                if not aggregate.empty:
                    row_groups.append(aggregate.iloc[0])
                    continue
            row_groups.extend(row for _, row in group.iterrows())
    else:
        row_groups = [row for _, row in frame.iterrows()]
    for row in row_groups:
        name = player_name(row)
        rid = alias_to_id.get(norm(name))
        if not rid:
            continue
        rec = records.setdefault(rid, {
            "name": name, "position": "MF", "minutes": 0.0, "matches": 0.0,
            "goals": 0.0, "assists": 0.0, "shots": 0.0, "sot": 0.0,
            "tackles_won": 0.0, "interceptions": 0.0,
            "aerial_won": 0.0, "aerial_lost": 0.0,
            "saves": 0.0, "sota": 0.0, "goals_against": 0.0,
            "clean_sheets": 0.0, "keeper_matches": 0.0,
            "yellow": 0.0, "red": 0.0,
            "plusminus90_weighted": 0.0, "plusminus90_weight": 0.0,
        })
        if stat_type == "standard":
            pos_col = find_column(row.index, "pos", "position")
            if pos_col is not None and pd.notna(row[pos_col]):
                rec["position"] = str(row[pos_col])
            rec["minutes"] += number(row, "playing time min", "min")
            rec["matches"] += number(row, "playing time mp", "mp")
            rec["goals"] += number(row, "performance gls", "gls")
            rec["assists"] += number(row, "performance ast", "ast")
            rec["yellow"] += number(row, "performance crdy", "crdy")
            rec["red"] += number(row, "performance crdr", "crdr")
        elif stat_type == "shooting":
            rec["shots"] += number(row, "standard sh", "sh")
            rec["sot"] += number(row, "standard sot", "sot")
        elif stat_type == "misc":
            rec["tackles_won"] += number(row, "performance tklw", "tklw")
            rec["interceptions"] += number(row, "performance int", "int")
            rec["aerial_won"] += number(row, "performance won", "won")
            rec["aerial_lost"] += number(row, "performance lost", "lost")
        elif stat_type == "keeper":
            rec["saves"] += number(row, "performance saves", "saves")
            rec["sota"] += number(row, "performance sota", "sota")
            rec["goals_against"] += number(row, "performance ga", "ga")
            rec["clean_sheets"] += number(row, "performance cs", "cs")
            rec["keeper_matches"] += number(row, "playing time mp", "mp")
        elif stat_type == "playing_time":
            pm = number(row, "team success +/-90", "team success plusminus90", "plusminus90")
            mins = number(row, "playing time min", "min")
            if mins > 0:
                rec["plusminus90_weighted"] += pm * mins
                rec["plusminus90_weight"] += mins

def make_ratings(records):
    rows = []
    for rid, rec in records.items():
        minutes = rec["minutes"]
        if minutes < 180:
            continue
        pos = position_group(rec["position"])
        matches = max(rec["matches"], 1.0)
        row = dict(rec)
        row["reep_id"] = rid
        row["pos_group"] = pos
        row["g_per90"] = rec["goals"] * 90 / minutes
        row["a_per90"] = rec["assists"] * 90 / minutes
        row["ga_per90"] = (rec["goals"] + rec["assists"]) * 90 / minutes
        row["shots_per90"] = rec["shots"] * 90 / minutes
        row["sot_pct"] = rec["sot"] / rec["shots"] * 100 if rec["shots"] else None
        row["tkl_per90"] = rec["tackles_won"] * 90 / minutes
        row["int_per90"] = rec["interceptions"] * 90 / minutes
        aerials = rec["aerial_won"] + rec["aerial_lost"]
        row["aerial_pct"] = rec["aerial_won"] / aerials * 100 if aerials else None
        row["save_pct"] = rec["saves"] / rec["sota"] * 100 if rec["sota"] else None
        row["cs_pct"] = rec["clean_sheets"] / rec["keeper_matches"] * 100 if rec["keeper_matches"] else None
        row["ga90"] = rec["goals_against"] * 90 / minutes if pos == "GK" else None
        row["plusminus90"] = (
            rec["plusminus90_weighted"] / rec["plusminus90_weight"]
            if rec["plusminus90_weight"] else None
        )
        rows.append(row)

    if not rows:
        return {}
    df = pd.DataFrame(rows)
    feature_sets = {
        "GK": [("save_pct", 1.0), ("cs_pct", 0.8), ("ga90", -0.8)],
        "DF": [("tkl_per90", 0.8), ("int_per90", 0.8), ("aerial_pct", 0.8),
               ("plusminus90", 0.7), ("ga_per90", 0.3)],
        "MF": [("ga_per90", 1.0), ("tkl_per90", 0.6), ("int_per90", 0.6),
               ("plusminus90", 0.7), ("shots_per90", 0.4)],
        "FW": [("g_per90", 1.0), ("a_per90", 0.6), ("sot_pct", 0.8),
               ("shots_per90", 0.5)],
    }
    for pos in ("GK", "DF", "MF", "FW"):
        group_index = df.index[df["pos_group"].eq(pos)]
        if len(group_index) < 2:
            continue
        for feature, direction in feature_sets[pos]:
            values = pd.to_numeric(df.loc[group_index, feature], errors="coerce")
            if values.notna().sum() >= 2:
                ranked = values.rank(pct=True, method="average") * 100
                df.loc[group_index, f"pct_{feature}"] = ranked if direction > 0 else 100 - ranked

    result = {}
    for row in df.to_dict("records"):
        pos = row["pos_group"]
        components = []
        for feature, weight in feature_sets[pos]:
            value = row.get(f"pct_{feature}")
            if value is not None and pd.notna(value):
                components.append((float(value), weight))
        if len(components) < 2:
            continue
        percentile = sum(value * weight for value, weight in components) / sum(w for _, w in components)
        confidence = min(1.0, math.sqrt(row["minutes"] / 900.0))
        adjusted = 50.0 + (percentile - 50.0) * confidence
        rating = int(round(40.0 + adjusted * 0.59))
        result[row["reep_id"]] = {
            "rating": max(40, min(99, rating)),
            "position": pos,
            "minutes": int(round(row["minutes"])),
            "confidence": round(confidence, 2),
            "components": len(components),
        }
    return result

def build_form(leagues, alias_to_id, ratings):
    """Derive recent form from recent player match reports across supported competitions."""
    form_scores = defaultdict(list)
    for index, league in enumerate(leagues):
        if index:
            time.sleep(7)
        try:
            reader = sd.FBref(
                leagues=league,
                seasons=SEASON_END_YEAR,
                data_dir=CACHE,
            )
            schedule = flat_frame(reader.read_schedule())
            if schedule.empty:
                continue
            game_date = {}
            team_games = defaultdict(list)
            for _, row in schedule.iterrows():
                gid = str(row.get("game_id") or "").strip()
                game = str(row.get("game") or "").strip()
                date_value = pd.to_datetime(row.get("date"), errors="coerce", utc=True)
                if not gid or gid == "nan" or pd.isna(date_value):
                    continue
                if row.get("match_report") is None or pd.isna(row.get("match_report")):
                    continue
                game_date[game] = date_value
                for col in ("home_team", "away_team"):
                    team = str(row.get(col) or "").strip()
                    if team:
                        team_games[team].append((date_value, gid))
            per_team = 5 if league == "Big 5 European Leagues Combined" else 3
            selected_ids = set()
            for games in team_games.values():
                games.sort(key=lambda item: item[0], reverse=True)
                selected_ids.update(gid for _, gid in games[:per_team])
            if not selected_ids:
                continue
            ids = sorted(selected_ids)
            print(f"FBref form [{index + 1}/{len(leagues)}] {league}: {len(ids)} recent match reports", flush=True)
            summary = flat_frame(reader.read_player_match_stats("summary", match_id=ids))
            try:
                keepers = flat_frame(reader.read_player_match_stats("keepers", match_id=ids))
            except Exception as exc:
                print(f"  goalkeeper match data unavailable: {type(exc).__name__}", flush=True)
                keepers = pd.DataFrame()
            try:
                misc = flat_frame(reader.read_player_match_stats("misc", match_id=ids))
            except Exception as exc:
                print(f"  miscellaneous match data unavailable: {type(exc).__name__}", flush=True)
                misc = pd.DataFrame()

            match_records = {}
            for frame, kind in ((summary, "summary"), (keepers, "keepers"), (misc, "misc")):
                if frame.empty:
                    continue
                for _, row in frame.iterrows():
                    name = player_name(row)
                    rid = alias_to_id.get(norm(name))
                    if not rid:
                        continue
                    game = str(row.get("game") or "").strip()
                    date_value = game_date.get(game)
                    if date_value is None:
                        date_value = pd.to_datetime(row.get("date"), errors="coerce", utc=True)
                    if pd.isna(date_value):
                        continue
                    key = (rid, game)
                    rec = match_records.setdefault(key, {
                        "date": date_value, "minutes": 0.0, "goals": 0.0,
                        "assists": 0.0, "shots": 0.0, "sot": 0.0,
                        "yellow": 0.0, "red": 0.0, "saves": 0.0,
                        "goals_against": 0.0, "clean_sheet": 0.0,
                        "tackles_won": 0.0, "interceptions": 0.0,
                        "aerial_won": 0.0, "is_keeper": False,
                    })
                    if kind == "summary":
                        rec["minutes"] = max(rec["minutes"], number(row, "playing time min", "min"))
                        rec["goals"] += number(row, "performance gls", "gls")
                        rec["assists"] += number(row, "performance ast", "ast")
                        rec["shots"] += number(row, "standard sh", "sh")
                        rec["sot"] += number(row, "standard sot", "sot")
                        rec["yellow"] += number(row, "performance crdy", "crdy")
                        rec["red"] += number(row, "performance crdr", "crdr")
                    elif kind == "keepers":
                        rec["is_keeper"] = True
                        rec["minutes"] = max(rec["minutes"], number(row, "playing time min", "min"))
                        rec["saves"] += number(row, "performance saves", "saves")
                        rec["goals_against"] += number(row, "performance ga", "ga")
                        rec["clean_sheet"] += number(row, "performance cs", "cs")
                    else:
                        rec["tackles_won"] += number(row, "performance tklw", "tklw")
                        rec["interceptions"] += number(row, "performance int", "int")
                        rec["aerial_won"] += number(row, "performance won", "won")

            for (rid, _game), rec in match_records.items():
                if rec["minutes"] < 10:
                    continue
                is_keeper = rec["is_keeper"] or ratings.get(rid, {}).get("position") == "GK"
                if is_keeper:
                    score = 6.0 + rec["saves"] * 0.10 - rec["goals_against"] * 0.35 + rec["clean_sheet"] * 0.6
                else:
                    score = (
                        6.0 + rec["goals"] * 1.1 + rec["assists"] * 0.75
                        + rec["sot"] * 0.12 + rec["shots"] * 0.025
                        + rec["tackles_won"] * 0.04 + rec["interceptions"] * 0.05
                        + rec["aerial_won"] * 0.02
                        - rec["yellow"] * 0.35 - rec["red"] * 1.5
                    )
                score = max(1.0, min(10.0, score))
                form_scores[rid].append((rec["date"], score))
        except Exception as exc:
            print(f"FBref form skipped for {league}: {type(exc).__name__}: {exc}", flush=True)

    result = {}
    for rid, values in form_scores.items():
        values.sort(key=lambda item: item[0], reverse=True)
        recent = values[:5]
        if recent:
            result[rid] = {
                "form": round(sum(score for _, score in recent) / len(recent), 1),
                "form_matches": len(recent),
            }
    return result

def main():
    canonical, names_by_id, alias_to_id = resolve_reep_aliases()
    discover_fbref_leagues()
    leagues = select_leagues()
    print(f"FBref competitions selected ({len(leagues)}): {', '.join(leagues)}", flush=True)

    records = {}
    processed = []
    for index, league in enumerate(leagues):
        if index:
            time.sleep(7)
        print(f"[{index + 1}/{len(leagues)}] FBref {league}", flush=True)
        try:
            reader = sd.FBref(leagues=league, seasons=SEASON_END_YEAR, data_dir=CACHE)
            before = len(records)
            for stat_type in ("standard", "shooting", "keeper", "misc", "playing_time"):
                frame = read_table(reader, stat_type)
                add_stat_rows(records, frame, stat_type, alias_to_id)
            if len(records) > before:
                processed.append(league)
        except Exception as exc:
            print(f"  competition skipped: {type(exc).__name__}: {exc}", flush=True)

    ratings = make_ratings(records)
    if not ratings:
        raise SystemExit("FBref returned no Reep-matched player ratings; refusing to publish an empty file.")

    form = build_form(processed, alias_to_id, ratings)
    by_name = {}
    ambiguous = set()
    for rid in set(ratings) | set(form):
        metric = ratings.get(rid)
        entry = {
            "name": canonical.get(rid, ""),
            "rating": metric["rating"] if metric else None,
            "position": metric["position"] if metric else None,
            "minutes": metric["minutes"] if metric else 0,
            "confidence": metric["confidence"] if metric else 0,
            "rating_source": "FBref-derived position-adjusted season performance index" if metric else "FBref recent match reports; no season rating",
        }
        if rid in form:
            entry.update(form[rid])
        for alias in names_by_id.get(rid, set()):
            key = norm(alias)
            if not key:
                continue
            existing = by_name.get(key)
            if existing and existing.get("reep_id") != rid:
                ambiguous.add(key)
            else:
                by_name[key] = {**entry, "reep_id": rid}
    for key in ambiguous:
        by_name.pop(key, None)

    payload = {
        "season": SEASON_LABEL,
        "source": "FBref player season statistics and recent match reports; identities cross-referenced against the public Reep register.",
        "rating_method": "Position-specific percentile index using available FBref standard, shooting, goalkeeping, miscellaneous and playing-time statistics. Minutes-based confidence adjustment. Not an official EA/FIFA rating.",
        "form_method": "Average derived match-performance score from up to the last five recorded appearances across supported FBref competitions. Not an official provider match rating.",
        "coverage": {
            "competitions_processed": len(processed),
            "competitions": processed,
            "reep_matched_players": len(ratings),
            "players_with_form": sum(1 for rid in ratings if rid in form),
            "name_aliases": len(by_name),
            "ambiguous_aliases_excluded": len(ambiguous),
        },
        "by_name": by_name,
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(json.dumps(payload["coverage"], ensure_ascii=False), flush=True)

if __name__ == "__main__":
    main()
