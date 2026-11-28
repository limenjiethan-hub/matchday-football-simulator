#!/usr/bin/env python3
"""Refresh senior men's national-team call-up snapshots from ScoutBase.

Only pages with an explicit current-squad table and at least 11 named players
are accepted. The script never derives a national team from club nationality.
"""
import json, pathlib, re, time, unicodedata
from urllib.parse import urljoin, urlparse
import requests
import pycountry
from bs4 import BeautifulSoup

ROOT = pathlib.Path(__file__).resolve().parents[1]
INDEX = ROOT / "index.html"
TARGET = ROOT / "data" / "national-squads-2026-11.json"
BASE = "https://www.scoutbase.football"
UA = "Mozilla/5.0 (compatible; MatchdayFootballSimulator/1.0; +https://github.com/limenjiethan-hub/matchday-football-simulator)"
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
    candidates = []
    for table in soup.find_all("table"):
        rows = table.find_all("tr")
        if rows:
            candidates.append(rows)
    role_rows = soup.select('[role="row"]')
    if role_rows:
        candidates.append(role_rows)
    for rows in candidates:
        for row_index, row in enumerate(rows):
            cells = row.find_all(["th", "td"])
            if not cells:
                cells = row.select('[role="columnheader"], [role="cell"], [role="gridcell"]')
            headers = [key(c.get_text(" ", strip=True)) for c in cells]
            if "player" in headers and ("pos" in headers or "position" in headers):
                return rows, headers, row_index
    return None, [], -1

def row_values(row):
    cells = row.find_all(["td", "th"])
    if not cells:
        cells = row.select('[role="columnheader"], [role="cell"], [role="gridcell"]')
    return [c.get_text(" ", strip=True) for c in cells]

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
            try:
                country = pycountry.countries.lookup(canonical)
                code = country.alpha_3.lower()
            except LookupError:
                code = None
        if code:
            pages[code] = canonical

    from concurrent.futures import ThreadPoolExecutor, as_completed

    def fetch_one(code, team_name):
        try:
            response = None
            for attempt in range(1):
                response = requests.get(f"{BASE}/nations/{code}/squad", headers={"User-Agent": UA}, timeout=(3, 6))
                if response.status_code != 429:
                    break
                time.sleep(2.0 * (attempt + 1))
            if response.status_code != 200:
                return team_name, None, f"{team_name}: HTTP {response.status_code}"
            page = BeautifulSoup(response.text, "html.parser")
            rows, headers, header_row = find_squad_table(page)
            if rows is None:
                title = page.title.get_text(" ", strip=True) if page.title else "no title"
                return team_name, None, f"{team_name}: no squad table ({title}; tables={len(page.find_all('table'))})"
            rows = rows[header_row + 1:]
            squad, seen = [], set()
            player_idx = headers.index("player")
            pos_idx = headers.index("pos") if "pos" in headers else headers.index("position")
            for row in rows:
                cells = row_values(row)
                if len(cells) <= max(player_idx, pos_idx):
                    continue
                player, pos = cells[player_idx].strip(), cells[pos_idx].strip().upper()
                if not player or key(player) in seen or pos not in {"GK", "DF", "MF", "FW"}:
                    continue
                seen.add(key(player))
                squad.append({"name": player, "position": pos})
            if len(squad) < 11:
                return team_name, None, f"{team_name}: only {len(squad)} listed players"
            return team_name, squad, None
        except Exception as exc:
            return team_name, None, f"{team_name}: {type(exc).__name__}: {exc}"

    accepted, failures = 0, []
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [pool.submit(fetch_one, code, name) for code, name in pages.items()]
        for future in as_completed(futures):
            team_name, squad, failure = future.result()
            if failure:
                failures.append(failure)
                continue
            teams[team_name] = squad
            sources[team_name] = "ScoutBase senior squad snapshot, current squad table; position and player list transcribed from published team page."
            accepted += 1
    if accepted == 0:
        raise SystemExit("No national squad rows could be parsed from ScoutBase; refusing to publish a misleading refresh.")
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
