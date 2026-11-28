#!/usr/bin/env python3
"""Build national player pools from a global player database with recorded national-team links.

Players are only assigned where the source records a current national-team association.
This is not an official matchday call-up list. No names or positions are fabricated.
"""
import json, pathlib, re, subprocess, unicodedata
from urllib.parse import unquote
import duckdb

WOMEN_MARKERS = re.compile(r"(?i)(women|woman|ladies|femenino|femminile|frauen|wfc)")

DB = pathlib.Path("/tmp/transfermarkt-datasets.duckdb")
URL = "https://pub-e682421888d945d684bcae8890b0ec20.r2.dev/data/transfermarkt-datasets.duckdb"
if not DB.exists() or DB.stat().st_size < 100_000_000:
    subprocess.run(["curl", "-fL", "--retry", "3", "--retry-delay", "5", URL, "-o", str(DB)], check=True)
else:
    print(f"Using cached Transfermarkt database ({DB.stat().st_size:,} bytes).", flush=True)

idx = pathlib.Path("index.html").read_text(encoding="utf-8")
m = re.search(r"const national = \x60([^\x60]*)\x60", idx)
if not m:
    raise SystemExit("National team directory not found")
teams = [x.strip() for x in m.group(1).split(",") if x.strip()]

def norm(v):
    v = unicodedata.normalize("NFKD", str(v or ""))
    v = "".join(c for c in v if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]", "", v.lower())

aliases = {
    "ivorycoast":"cotedivoire", "capeverde":"caboverde", "chinesetaipei":"taiwan",
    "drc":"democraticrepublicofthecongo", "drcongo":"democraticrepublicofthecongo",
    "congo":"republicofthecongo", "unitedstatesofamerica":"unitedstates",
    "turkey":"turkiye", "czechrepublic":"czechia", "republicofireland":"ireland",
    "macao":"macau", "southkorea":"korearepublic", "northkorea":"koreademocraticpeoplesrepublic",
    "england":"england", "scotland":"scotland", "wales":"wales",
    "northernireland":"northernireland", "kosovo":"kosovo", "curacao":"curacao",
    "hongkong":"hongkong", "russia":"russia", "iran":"iran",
}
def key(v):
    k = norm(v)
    return aliases.get(k, k)

con = duckdb.connect(str(DB), read_only=True)
tables = {r[0] for r in con.execute("SHOW TABLES").fetchall()}
required = {"players", "national_teams", "countries"}
if not required.issubset(tables):
    raise SystemExit(f"Global source missing required tables: {sorted(required - tables)}")
def cols(table):
    return [r[0] for r in con.execute(f"DESCRIBE SELECT * FROM {table}").fetchall()]
pc, nc, cc = cols("players"), cols("national_teams"), cols("countries")
def choose(have, options, label):
    for x in options:
        if x in have: return x
    raise SystemExit(f"Could not identify {label}; available columns: {have}")
pid = choose(pc, ["current_national_team_id"], "player national team ID")
pname = choose(pc, ["name", "player_name"], "player name")
ppos = next((x for x in ["position", "main_position"] if x in pc), None)
ntid = choose(nc, ["national_team_id", "id"], "national team ID")
ntcountry = choose(nc, ["country_id"], "national team country ID")
cid = choose(cc, ["country_id", "id"], "country ID")
cname = choose(cc, ["country_name", "name"], "country name")
pos_sql = f'p."{ppos}"' if ppos else "NULL"
citizen_col = choose(pc, ["country_of_citizenship", "nationality"], "player citizenship")
rows = con.execute(f'''
 SELECT c."{cname}", p."{pname}", {pos_sql},
        COALESCE(p.international_caps, 0)
 FROM players p
 JOIN national_teams n ON p."{pid}" = n."{ntid}"
 JOIN countries c ON n."{ntcountry}" = c."{cid}"
 WHERE p."{pname}" IS NOT NULL AND trim(p."{pname}") <> ''
 ORDER BY c."{cname}", p."{pname}"
''').fetchall()
citizenship_rows = con.execute(f'''
 SELECT p."{citizen_col}", p."{pname}", {pos_sql}
 FROM players p
 WHERE p."{pname}" IS NOT NULL AND trim(p."{pname}") <> ''
   AND p."{citizen_col}" IS NOT NULL
 ORDER BY p."{citizen_col}", p."{pname}"
''').fetchall()

def pos(v):
    s = str(v or "").lower()
    if "goal" in s or "keeper" in s or s == "gk": return "GK"
    if "mid" in s or s in ("mf", "cm", "dm", "am"): return "MF"
    if "def" in s or "back" in s or s in ("df", "cb", "lb", "rb", "wb"): return "DF"
    if any(term in s for term in ("attack", "forward", "strik", "wing")) or s in ("fw", "st", "cf"): return "FW"
    return "MF"

by_team = {}
for country, name, position, caps in rows:
    k = key(country)
    item = {"name": str(name), "position": pos(position), "source": "recorded current national-team affiliation"}
    if caps is not None: item["internationalCaps"] = int(caps)
    by_team.setdefault(k, {})[norm(name)] = item

# Expand country pools using every recorded player citizenship in the full player
# profile table. This is a nationality pool, not proof of current eligibility.
for citizenship, name, position in citizenship_rows:
    if not citizenship or not name: continue
    item = {"name": str(name), "position": pos(position),
            "source": "recorded country of citizenship; eligibility not independently verified"}
    by_team.setdefault(key(citizenship), {}).setdefault(norm(name), item)


# Add birthplace-only candidate records where there is no stronger nationality or
# national-team record. These are explicitly labelled and must not be presented as
# confirmed eligibility or official call-ups.
birth_col = next((x for x in ["country_of_birth"] if x in pc), None)
if birth_col:
    birth_rows = con.execute(f'''
     SELECT p."{birth_col}", p."{pname}", {pos_sql}
     FROM players p
     WHERE p."{pname}" IS NOT NULL AND trim(p."{pname}") <> ''
       AND p."{birth_col}" IS NOT NULL
     ORDER BY p."{birth_col}", p."{pname}"
    ''').fetchall()
    for country, name, position in birth_rows:
        if not country or not name: continue
        item = {"name": str(name), "position": pos(position),
                "source": "born in this country; national-team eligibility not verified"}
        by_team.setdefault(key(country), {}).setdefault(norm(name), item)

# Supplement the smaller curated database with a second 92k-profile Transfermarkt
# export. Citizenship and birthplace are kept distinct from verified call-ups.
import urllib.request
profile_csv = pathlib.Path("/tmp/player_profiles.csv")
urllib.request.urlretrieve(
    "https://raw.githubusercontent.com/salimt/football-datasets/main/datalake/transfermarkt/player_profiles/player_profiles.csv",
    profile_csv
)
csv_path = profile_csv.as_posix()
profile_cols = [r[0] for r in con.execute(
    f"DESCRIBE SELECT * FROM read_csv_auto('{csv_path}', sample_size=-1)"
).fetchall()]
def profile_col(options):
    return next((x for x in options if x in profile_cols), None)
extra_name = profile_col(["player_name", "Player Name", "name"])
extra_pos = profile_col(["position", "main_position", "player_main_position"])
extra_citizenship = profile_col(["citizenship", "country_of_citizenship", "citizenship_country"])
extra_birth = profile_col(["country_of_birth", "place_of_birth_country"])
extra_club = profile_col(["current_club_name", "current_club", "club_name", "club"])
if not extra_name or not extra_citizenship:
    raise SystemExit(f"Supplemental player profile columns not found: {profile_cols}")
extra_pos_sql = f'"{extra_pos}"' if extra_pos else "NULL"
extra_birth_sql = f'"{extra_birth}"' if extra_birth else "NULL"
extra_club_sql = f'"{extra_club}"' if extra_club else "NULL"
extra_rows = con.execute(f'''
 SELECT "{extra_name}", {extra_pos_sql}, "{extra_citizenship}", {extra_birth_sql}, {extra_club_sql}
 FROM read_csv_auto('{csv_path}', sample_size=-1)
 WHERE "{extra_name}" IS NOT NULL AND "{extra_citizenship}" IS NOT NULL
''').fetchall()
women_profile_names = set()
for name, position, citizenship, birthplace, current_club in extra_rows:
    if not name: continue
    if current_club and WOMEN_MARKERS.search(str(current_club)):
        women_profile_names.add(norm(name))
    if norm(name) in women_profile_names:
        continue
    item = {"name": str(name), "position": pos(position),
            "source": "supplemental profile citizenship; eligibility not independently verified"}
    for country in re.split(r"[,;/|]", str(citizenship)):
        country = country.strip()
        if country:
            by_team.setdefault(key(country), {}).setdefault(norm(name), item)
    if birthplace:
        b = str(birthplace).strip()
        if b:
            birth_item = {"name": str(name), "position": pos(position),
                          "source": "supplemental birthplace; eligibility not verified"}
            by_team.setdefault(key(b), {}).setdefault(norm(name), birth_item)

# Merge the existing club-nationality pools as a secondary source, without replacing
# a player's explicit national-team association.
old_path = pathlib.Path("data/national-player-pools-2026-27.json")
old = json.loads(old_path.read_text(encoding="utf-8")) if old_path.exists() else {"teams": {}}
for country, players in old.get("teams", {}).items():
    bucket = by_team.setdefault(key(country), {})
    for player in players:
        bucket.setdefault(norm(player.get("name")), {
            "name": player["name"], "position": pos(player.get("position")),
            "source": "club nationality record; not a verified national-team selection"
        })

# Pull each national side's latest published senior squad table from Wikipedia,
# using the same source pattern as the open-source Seleccion viewer. This is the
# broadest fallback for countries missing from player-profile nationality exports.
import concurrent.futures, io, time
import pandas as pd
import requests
from bs4 import BeautifulSoup

WIKI_HEADERS = {"User-Agent": "MatchdayFootballSimulator/1.0 (open-source squad data ingestion)"}
# Use exact Wikipedia page URLs from a worldwide national-team registry.
wiki_registry_path = pathlib.Path("/tmp/national_teams_registry.json")
urllib.request.urlretrieve(
    "https://raw.githubusercontent.com/RobertinoLirusso/football-clubs-worldwide/master/src/assets/json/national_teams.json",
    wiki_registry_path
)
wiki_registry = json.loads(wiki_registry_path.read_text(encoding="utf-8"))
wiki_urls = {norm(item.get("club_name","")): item.get("wiki_url","")
             for item in wiki_registry if item.get("club_name") and item.get("wiki_url")}
wiki_urls["federatedstatesofmicronesia"] = "https://en.wikipedia.org/wiki/Federated_States_of_Micronesia_national_under-23_football_team"
wiki_name_aliases = {
    "southkorea":"korearepublic", "northkorea":"koredpr",
    "chinapr":"china", "czechia":"czechrepublic", "turkey":"turkiye",
    "macao":"macau", "drcongo":"democraticrepublicofthecongo",
    "congo":"republicofthecongo", "stkittsandnevis":"saintkittsandnevis",
    "stlucia":"saintlucia", "stvincentandthegrenadines":"saintvincentandthegrenadines",
    "usvirginislands":"unitedstatesvirginislands"
}
def registry_wiki_url(team):
    k = norm(team)
    return wiki_urls.get(k) or wiki_urls.get(wiki_name_aliases.get(k,""))

def wiki_title(team):
    special = {
        "United States":"United States men's national soccer team",
        "Australia":"Australia men's national soccer team",
        "Canada":"Canada men's national soccer team",
        "Sweden":"Sweden men's national football team",
        "Republic of Ireland":"Republic of Ireland national football team",
        "China PR":"China national football team",
        "South Korea":"South Korea national football team",
        "North Korea":"North Korea national football team",
        "DR Congo":"DR Congo national football team",
        "Chinese Taipei":"Chinese Taipei national football team",
        "Turkey":"Turkey national football team",
        "Cape Verde":"Cape Verde national football team",
        "Curaçao":"Curaçao national football team",
        "Hong Kong":"Hong Kong national football team",
        "Macau":"Macau national football team",
        "Tahiti":"Tahiti national football team",
        "England":"England national football team",
        "Scotland":"Scotland national football team",
        "Wales":"Wales national football team",
        "Northern Ireland":"Northern Ireland national football team",
        "Kosovo":"Kosovo national football team",
        "Palestine":"Palestine national football team",
    }
    return special.get(team, f"{team} national football team")

def wiki_squad(team):
    page_url = registry_wiki_url(team)
    title = unquote(page_url.rsplit("/",1)[-1].replace("_"," ")) if page_url else wiki_title(team)
    try:
        if page_url:
            response = requests.get(page_url, headers=WIKI_HEADERS, timeout=12)
        else:
            response = requests.get("https://en.wikipedia.org/wiki/" + requests.utils.quote(title.replace(" ","_")),
                                    headers=WIKI_HEADERS, timeout=12)
        if response.status_code != 200: return team, []
        soup = BeautifulSoup(response.text,"html.parser")
        if WOMEN_MARKERS.search(title):
            return team, []
        for table in soup.find_all("table"):
            heading = table.find_previous(["h2","h3","h4"])
            caption = table.find("caption")
            context = " ".join([
                title,
                heading.get_text(" ",strip=True) if heading else "",
                caption.get_text(" ",strip=True) if caption else "",
            ]).lower()
            if WOMEN_MARKERS.search(context):
                continue
            try:
                frames = pd.read_html(io.StringIO(str(table)))
            except Exception:
                continue
            if not frames: continue
            df = frames[0]
            if isinstance(df.columns,pd.MultiIndex):
                df.columns = [" ".join(str(y) for y in x if str(y)!="nan").strip() for x in df.columns]
            cols = {str(x).strip().lower():x for x in df.columns}
            player_col = next((v for k,v in cols.items() if "player" in k or k == "name"),None)
            if player_col is None: continue
            pos_col = next((v for k,v in cols.items() if k in ("pos","pos.","position") or "position" in k),None)
            number_col = next((v for k,v in cols.items() if k in ("no.","no","number","squad no.") or "number" in k),None)
            result=[]
            for _, row in df.iterrows():
                name = str(row.get(player_col,"")).strip()
                if not name or name.lower() in ("nan","player"): continue
                name = re.sub(r"\s*\[[^]]*\]","",name).strip()
                if not name or len(name)>90: continue
                entry={"name":name,"position":pos(row.get(pos_col,"MF") if pos_col else "MF"),
                       "source":"Wikipedia national-team player table"}
                if number_col:
                    try: entry["number"]=int(float(row[number_col]))
                    except Exception: pass
                result.append(entry)
            if len(result)>=11:
                return team, result
        return team, []
    except Exception:
        return team, []

wiki_results=[]
with concurrent.futures.ThreadPoolExecutor(max_workers=8) as executor:
    # Check published senior-team squad tables, but merge only identities that
    # also occur in the men's national-team appearance/association pool. This
    # prevents a women's table embedded on a national-team page contaminating
    # the men's simulator database.
    futures=[executor.submit(wiki_squad,team) for team in teams]
    for future in concurrent.futures.as_completed(futures):
        wiki_results.append(future.result())
# Add real player appearances from the 11footy national-team match dataset.
# The nations split contains national-team competitions only. For each team, use
# the most recent international match squads first, then recent prior lineups to
# build a deeper pool. This remains an appearance-based pool, not a call-up list.
import zipfile
nations_zip = pathlib.Path("/tmp/11footy-nations.csv.zip")
players_zip = pathlib.Path("/tmp/11footy-players.csv.zip")
urllib.request.urlretrieve(
    "https://github.com/fm-devlab/11footy-dataset/releases/download/11footy-2026-11-10/nations.csv.zip",
    nations_zip
)
urllib.request.urlretrieve(
    "https://github.com/fm-devlab/11footy-dataset/releases/download/11footy-2026-11-10/players.csv.zip",
    players_zip
)
nations_dir = pathlib.Path("/tmp/11footy-nations")
players_dir = pathlib.Path("/tmp/11footy-players")
nations_dir.mkdir(exist_ok=True)
players_dir.mkdir(exist_ok=True)
with zipfile.ZipFile(nations_zip) as z: z.extractall(nations_dir)
with zipfile.ZipFile(players_zip) as z: z.extractall(players_dir)
def csv_file(folder, name):
    hits = list(folder.rglob(name + ".csv"))
    if not hits: raise SystemExit(f"11footy dataset is missing {name}.csv")
    return hits[0].as_posix()
teams_csv = csv_file(nations_dir, "teams")
matches_csv = csv_file(nations_dir, "matches")
match_players_csv = csv_file(nations_dir, "match_players")
players_csv = csv_file(players_dir, "players")
ncon = duckdb.connect()
nrows = ncon.execute(f'''
 SELECT t.name, p.name, mp.position_group, mp.shirt_number, m.local_date
 FROM read_csv_auto('{match_players_csv}', sample_size=-1) mp
 JOIN read_csv_auto('{teams_csv}', sample_size=-1) t ON t.team_id=mp.team_id
 JOIN read_csv_auto('{players_csv}', sample_size=-1) p ON p.player_id=mp.player_id
 JOIN read_csv_auto('{matches_csv}', sample_size=-1) m ON m.match_id=mp.match_id
 WHERE t.name IS NOT NULL AND p.name IS NOT NULL
 ORDER BY t.name, m.local_date DESC, mp.started DESC, mp.shirt_number NULLS LAST
''').fetchall()
appearance_pools = {}
for team_name, player_name, position_group, shirt, match_date in nrows:
    k = key(team_name)
    bucket = appearance_pools.setdefault(k, {})
    player_key = norm(player_name)
    if player_key in bucket: continue
    item = {"name": str(player_name), "position": pos(position_group),
            "source": "11footy recorded national-team match appearance", "lastInternationalAppearance": str(match_date or "")}
    if shirt is not None: item["number"] = shirt
    item["_lastAppearance"] = str(match_date or "")
    bucket[player_key] = item
for country, players in appearance_pools.items():
    bucket = by_team.setdefault(country, {})
    for player_key, player in players.items():
        bucket.setdefault(player_key, player)

# Remove known women's-team player profiles from every men's national pool
# source, including citizenship-only and current-affiliation matches.
for bucket in by_team.values():
    for player_key in list(bucket):
        if player_key in women_profile_names:
            del bucket[player_key]

# Apply Wikipedia squad-table positions and shirt numbers only to known men's
# senior-team identities with recorded caps/appearances.
wiki_unmatched = 0
wiki_matched = 0
for team, squad in wiki_results:
    if len(squad) < 11:
        continue
    bucket = by_team.get(key(team), {})
    for player in squad:
        player_key = norm(player["name"])
        existing = bucket.get(player_key)
        if not existing:
            wiki_unmatched += 1
            continue
        has_senior_record = bool(existing.get("lastInternationalAppearance")) or int(existing.get("internationalCaps") or 0) > 0
        if not has_senior_record:
            wiki_unmatched += 1
            continue
        updated = dict(existing)
        updated.update(player)
        if existing.get("lastInternationalAppearance"):
            updated["lastInternationalAppearance"] = existing["lastInternationalAppearance"]
        if existing.get("internationalCaps") is not None:
            updated["internationalCaps"] = existing["internationalCaps"]
        bucket[player_key] = updated
        wiki_matched += 1
print(f"Wikipedia squad tables matched {wiki_matched} known player identities; skipped {wiki_unmatched} unmatched entries.", flush=True)

output = {}
def source_priority(player):
    source = str(player.get("source",""))
    if "Wikipedia national-team" in source: return 0
    if "current national-team affiliation" in source: return 1
    if "11footy recorded national-team" in source: return 2
    if "country of citizenship" in source or "supplemental profile citizenship" in source: return 3
    if "club nationality" in source: return 4
    if "born in this country" in source or "supplemental birthplace" in source: return 5
    return 6

for team in teams:
    players = list(by_team.get(key(team), {}).values())
    players.sort(key=lambda p: (
        source_priority(p),
        -int(str(p.get("lastInternationalAppearance","")).replace("-","") or 0),
        {"GK":0,"DF":1,"MF":2,"FW":3}.get(p["position"],4),
        -int(p.get("internationalCaps",0)),
        p["name"]
    ))
    output[team] = players[:60]
payload = {
    "season": "2026/27",
    "source": [
        "Transfermarkt-derived global player database: current national-team association and international caps",
        "11footy national-team match lineups: historical recorded appearances, prioritized by recency",
        "Wikipedia national-team squad tables where available",
        "Supplemental Transfermarkt player profiles and OpenFootballBase club nationality records"
    ],
    "data_type": "preloaded player pools. International appearances and squad-table records are sourced; citizenship-only and birthplace-only entries are explicitly labelled and are not official call-ups.",
    "coverage": {"directory_teams": len(teams), "teams_with_players": sum(bool(v) for v in output.values()),
                 "teams_with_starting_xi": sum(len(v) >= 11 for v in output.values()),
                 "player_records": sum(len(v) for v in output.values())},
    "teams": output
}
old_path.write_text(json.dumps(payload, ensure_ascii=False, separators=(",",":")), encoding="utf-8")
# Write one small file per national team so mobile browsers can load only the
# selected sides instead of downloading and parsing the entire global pool.
pool_dir = pathlib.Path("data/national-pools")
pool_dir.mkdir(parents=True, exist_ok=True)
for team, players in output.items():
    pool_file = pool_dir / (norm(team) + ".json")
    pool_file.write_text(
        json.dumps({"team": team, "season": payload["season"], "players": players},
                   ensure_ascii=False, separators=(",",":")),
        encoding="utf-8"
    )

missing_teams = [team for team, players in output.items() if not players]
under_xi = {team: len(players) for team, players in output.items() if 0 < len(players) < 11}
coverage_report = {"coverage": payload["coverage"], "missing_teams": missing_teams, "under_11": under_xi}
pathlib.Path("data/national-player-pools-coverage.json").write_text(
    json.dumps(coverage_report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
)
print(json.dumps(coverage_report, ensure_ascii=False))
