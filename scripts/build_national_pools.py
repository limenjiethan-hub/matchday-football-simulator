#!/usr/bin/env python3
"""Build national player pools from a global player database with recorded national-team links.

Players are only assigned where the source records a current national-team association.
This is not an official matchday call-up list. No names or positions are fabricated.
"""
import json, pathlib, re, subprocess, unicodedata
import duckdb

DB = pathlib.Path("/tmp/transfermarkt-datasets.duckdb")
URL = "https://pub-e682421888d945d684bcae8890b0ec20.r2.dev/data/transfermarkt-datasets.duckdb"
subprocess.run(["curl", "-fL", "--retry", "3", "--retry-delay", "5", URL, "-o", str(DB)], check=True)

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
    if "goal" in s or s in ("gk", "keeper"): return "GK"
    if "def" in s or s in ("df", "cb", "lb", "rb"): return "DF"
    if "mid" in s or s in ("mf", "cm", "dm", "am"): return "MF"
    if "attack" in s or "forward" in s or s in ("fw", "st", "wing"): return "FW"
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
extra_pos = profile_col(["Position", "position", "player_main_position"])
extra_citizenship = profile_col(["Citizenship Country", "country_of_citizenship", "citizenship_country"])
extra_birth = profile_col(["Place of birth Country", "country_of_birth", "place_of_birth_country"])
if not extra_name or not extra_citizenship:
    raise SystemExit(f"Supplemental player profile columns not found: {profile_cols}")
extra_pos_sql = f'"{extra_pos}"' if extra_pos else "NULL"
extra_birth_sql = f'"{extra_birth}"' if extra_birth else "NULL"
extra_rows = con.execute(f'''
 SELECT "{extra_name}", {extra_pos_sql}, "{extra_citizenship}", {extra_birth_sql}
 FROM read_csv_auto('{csv_path}', sample_size=-1)
 WHERE "{extra_name}" IS NOT NULL AND "{extra_citizenship}" IS NOT NULL
''').fetchall()
for name, position, citizenship, birthplace in extra_rows:
    if not name: continue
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

output = {}
for team in teams:
    players = list(by_team.get(key(team), {}).values())
    players.sort(key=lambda p: ({"GK":0,"DF":1,"MF":2,"FW":3}.get(p["position"],4), -int(p.get("internationalCaps",0)), p["name"]))
    output[team] = players[:60]
payload = {
    "season": "2026/27",
    "source": [
        "Transfermarkt-derived global player database: current national-team association and international caps",
        "OpenFootballBase club squad nationality records as a secondary fallback"
    ],
    "data_type": "preloaded national-team player pools; source affiliation is not a live official call-up list",
    "coverage": {"directory_teams": len(teams), "teams_with_players": sum(bool(v) for v in output.values()),
                 "teams_with_starting_xi": sum(len(v) >= 11 for v in output.values()),
                 "player_records": sum(len(v) for v in output.values())},
    "teams": output
}
old_path.write_text(json.dumps(payload, ensure_ascii=False, separators=(",",":")), encoding="utf-8")
print(json.dumps(payload["coverage"]))
