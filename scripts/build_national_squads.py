#!/usr/bin/env python3
"""Refresh senior men's national-team call-up snapshots from ScoutBase.

Only pages with an explicit current-squad table and at least 11 named players
are accepted. The script never derives a national team from club nationality.
"""
import json, pathlib, re, time, unicodedata
from urllib.parse import urljoin, urlparse
import requests
import country_converter as coco
from bs4 import BeautifulSoup

ROOT = pathlib.Path(__file__).resolve().parents[1]
INDEX = ROOT / "index.html"
TARGET = ROOT / "data" / "national-squads-2026-11.json"
BASE = "https://www.scoutbase.football"
UA = "MatchdayFootballSimulator/1.0 (open data refresh; contact via GitHub repository)"
SESSION = requests.Session()
SESSION.headers.update({"User-Agent": UA})

def key(value):
    value = unicodedata.normalize("NFKD", value or "")
    value = "".join(c for c in value if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]", "", value.lower())

def canonical_names():
    source = INDEX.read_text(encoding="utf-8")
    start = source.find("const national = `")
    if start < 0:
        raise RuntimeError("Could not find the app's national-team directory")
    start += len("const national = `")
    end = source.find("`", start)
    if end < 0:
        raise RuntimeError("Could not finish reading the national-team directory")
    return {key(name): name.strip() for name in source[start:end].split(",")}

def find_squad_table(soup):
    for table in soup.find_all("table"):
        rows = table.find_all("tr")
        if not rows:
            continue
        headers = [key(c.get_text(" ", strip=True)) for c in rows[0].find_all(["th", "td"])]
        if "player" in headers and ("pos" in headers or "position" in headers):
            return table, headers
    return None, []

def main():
    names = canonical_names()
    existing = json.loads(TARGET.read_text(encoding="utf-8")) if TARGET.exists() else {"teams": {}, "sources": {}}
    teams = dict(existing.get("teams", {}))
    sources = dict(existing.get("sources", {}))
    # ScoutBase uses FIFA three-letter country codes in /nations/{code}.
    # Resolve every app directory entry directly instead of relying on homepage links.
    overrides = {
        "England":"eng", "Scotland":"sco", "Wales":"wal", "Northern Ireland":"nir",
        "Kosovo":"kvx", "Malaysia":"mas", "Singapore":"sgp", "China PR":"chn",
        "Ivory Coast":"civ", "South Korea":"kor", "North Korea":"prk",
        "Cape Verde":"cpv", "Curaçao":"cuw", "Chinese Taipei":"tpe",
        "DR Congo":"cod", "Congo":"cgo", "Republic of Ireland":"irl",
        "United States":"usa", "Macao":"mac", "Tahiti":"tah",
        "New Caledonia":"ncl", "Faroe Islands":"fro", "Hong Kong":"hkg",
        "Puerto Rico":"pur", "Guam":"gum", "Bonaire":"bon",
        "Montserrat":"msr", "Anguilla":"aia", "Aruba":"aru",
        "Bermuda":"ber", "Cayman Islands":"cay", "Gibraltar":"gib",
        "Turks and Caicos Islands":"tca", "US Virgin Islands":"vir",
        "British Virgin Islands":"vgb", "St Kitts and Nevis":"skn",
        "St Lucia":"lca", "St Vincent and the Grenadines":"vin",
        "Cook Islands":"cok", "American Samoa":"asa"
    }
    pages = {}
    for canonical in names.values():
        code = overrides.get(canonical)
        if not code:
            converted = coco.convert(names=canonical, to="FIFA", not_found=None)
            if converted and str(converted).lower() not in {"none", "not found", "nan"}:
                code = str(converted).lower()
        if code:
            pages[code] = canonical

    accepted = 0
    failures = []
    for code, team_name in sorted(pages.items(), key=lambda x: x[1]):
        try:
            response = SESSION.get(f"{BASE}/nations/{code}/squad", timeout=25)
            if response.status_code != 200:
                failures.append(f"{team_name}: HTTP {response.status_code}")
                continue
            page = BeautifulSoup(response.text, "html.parser")
            table, headers = find_squad_table(page)
            if table is None:
                failures.append(f"{team_name}: no published squad table")
                continue
            rows = table.find_all("tr")[1:]
            squad, seen = [], set()
            for row in rows:
                cells = [c.get_text(" ", strip=True) for c in row.find_all(["td", "th"])]
                if len(cells) <= max(headers.index("player"), headers.index("pos") if "pos" in headers else headers.index("position")):
                    continue
                player = cells[headers.index("player")].strip()
                pos_idx = headers.index("pos") if "pos" in headers else headers.index("position")
                pos = cells[pos_idx].strip().upper()
                if not player or key(player) in seen or pos not in {"GK","DF","MF","FW"}:
                    continue
                seen.add(key(player))
                squad.append({"name": player, "position": pos})
            if len(squad) < 11:
                failures.append(f"{team_name}: only {len(squad)} listed players")
                continue
            teams[team_name] = squad
            sources[team_name] = f"ScoutBase senior squad snapshot, accessed from /nations/{code}/squad; positions and player list transcribed from published current-squad table."
            accepted += 1
            time.sleep(0.25)
        except Exception as exc:
            failures.append(f"{team_name}: {type(exc).__name__}: {exc}")
    payload = {
        "season": "November 2026",
        "source": "ScoutBase senior national-team squad snapshots; The FA and FAS announcements retained where no ScoutBase update is available.",
        "teams": teams,
        "sources": sources,
        "refresh": {"provider": "ScoutBase", "pages_discovered": len(pages), "squads_refreshed": accepted,
                    "teams_without_published_squad": failures}
    }
    TARGET.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Discovered {len(pages)} directory nations; refreshed {accepted} verified squads; total stored {sum(len(v) >= 11 for v in teams.values())}.")
    print(f"Pages without usable published squad: {len(failures)}")
    if failures:
        print("\n".join(failures[:80]))

if __name__ == "__main__":
    main()
