#!/usr/bin/env python3
"""Build season-partitioned club squad indexes from every OpenFootballBase release season.

Source data is Wikipedia/Wikidata-derived. Missing squads remain missing; this
script never fills gaps with inferred player names or fabricated ratings.
"""
import json, os, pathlib, tarfile, urllib.request
import duckdb, re, unicodedata
import pycountry

TAG = os.environ.get("OFB_TAG", "data-1.26.0")
URL = f"https://github.com/florentfougeres/OpenFootballBase-Data/releases/download/{TAG}/openfootballbase-data.tar.gz"
archive = pathlib.Path("/tmp/ofb-data.tar.gz")
root = pathlib.Path("/tmp/ofb-data")
out = pathlib.Path("data")
out.mkdir(exist_ok=True)

urllib.request.urlretrieve(URL, archive)
root.mkdir(exist_ok=True)
with tarfile.open(archive, "r:gz") as tf:
    tf.extractall(root, filter="data")

files = sorted(root.glob("**/squad/*.parquet"))
if not files:
    raise SystemExit("No season squad Parquet files found in release")

con = duckdb.connect()
paths = [str(p).replace("'", "''") for p in files]
sql_paths = "[" + ",".join("'" + p + "'" for p in paths) + "]"
rows = con.execute(f"""
 SELECT season, club, player, shirt_number, position, nationality
 FROM read_parquet({sql_paths}, union_by_name=true)
 WHERE player IS NOT NULL AND trim(player) <> ''
 ORDER BY season, club, shirt_number NULLS LAST, player
""").fetchall()

by_season = {}
for season, club, player, shirt, pos, nat in rows:
    if not season or not club or not player:
        continue
    clubs = by_season.setdefault(str(season), {})
    squad = clubs.setdefault(str(club), [])
    entry = {"name": str(player)}
    if shirt is not None: entry["number"] = shirt
    if pos: entry["position"] = str(pos)
    if nat: entry["nationality"] = str(nat)
    squad.append(entry)

manifest = {
    "source": "OpenFootballBase",
    "source_release": TAG,
    "description": "Season-specific club squad snapshots. Source coverage varies by league and season; absent clubs are not assigned invented squads.",
    "seasons": []
}
total_clubs = total_players = 0
for season, clubs in sorted(by_season.items()):
    slug = season.replace("/", "-")
    payload = {
        "season": season,
        "source": "OpenFootballBase / Wikipedia and Wikidata",
        "source_release": TAG,
        "clubs": clubs
    }
    target = out / f"squads-{slug}.json"
    target.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    players = sum(len(v) for v in clubs.values())
    total_clubs += len(clubs)
    total_players += players
    manifest["seasons"].append({
        "label": season, "file": target.name,
        "clubs_with_squads": len(clubs), "players": players,
        "bytes": target.stat().st_size
    })
    print(f"{season}: {len(clubs)} clubs, {players} players, {target.stat().st_size} bytes")


# Build national-team player pools from the same real, season-specific club records.
# These are eligible-player pools grouped by recorded nationality, NOT claimed
# official call-up lists. This gives every country a populated data source where
# the source records contain enough players, without fabricating names.
def norm(value):
    value = unicodedata.normalize("NFKD", str(value or ""))
    value = "".join(c for c in value if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]", "", value.lower())

index_text = pathlib.Path("index.html").read_text(encoding="utf-8")
match = re.search(r"const national = \`([^\`]*)\`", index_text)
if not match:
    raise SystemExit("Could not read national-team directory for player-pool generation")
national_names = [x.strip() for x in match.group(1).split(",") if x.strip()]
aliases = {
    "england":"england", "scotland":"scotland", "wales":"wales",
    "northernireland":"northernireland", "kosovo":"kosovo",
    "southkorea":"southkorea", "northkorea":"northkorea",
    "ivorycoast":"cotedivoire", "capeverde":"caboverde",
    "curacao":"curacao", "chinesetaipei":"taiwan",
    "drc":"democraticrepublicofthecongo", "drcongo":"democraticrepublicofthecongo",
    "congo":"republicofthecongo", "unitedstates":"unitedstates",
    "unitedstatesofamerica":"unitedstates", "turkey":"turkiye",
    "czechrepublic":"czechia", "republicofireland":"ireland",
    "macao":"macau", "hongkong":"hongkong",
}
def country_key(value):
    k = norm(value)
    return aliases.get(k, k)

# Use the latest published season in this release for the global player pool.
latest_season = sorted(by_season.keys())[-1]
nationality_index = {}
for clubs in by_season[latest_season].values():
    for player in clubs:
        # Re-read the original player metadata from the generated club records.
        pass
# Rebuild from raw rows to retain nationality and position exactly as sourced.
seen_by_country = {}
for season, club, player, shirt, pos, nat in rows:
    if str(season) != latest_season or not player or not nat or not pos:
        continue
    entry = {"name": str(player), "position": str(pos)}
    if shirt is not None:
        entry["number"] = shirt
    k = country_key(nat)
    seen_by_country.setdefault(k, {})[norm(player)] = entry

national_pools = {}
for country in national_names:
    k = country_key(country)
    pool = list(seen_by_country.get(k, {}).values())
    # Keep source order deterministic and cap very broad pools to a useful roster.
    pool.sort(key=lambda p: ({"GK":0,"DF":1,"MF":2,"FW":3}.get(str(p["position"]).upper(),4), p["name"]))
    if len(pool) >= 11:
        national_pools[country] = pool[:60]

pool_payload = {
    "season": latest_season,
    "source": "OpenFootballBase club-season squad records grouped by the recorded player nationality",
    "data_type": "nationality-based player pools; not official national-team call-up lists",
    "teams": national_pools
}
(out / "national-player-pools-2026-27.json").write_text(
    json.dumps(pool_payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8"
)
print(f"Built nationality-based player pools for {len(national_pools)} of {len(national_names)} national teams.")

(out / "squads-manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
print(f"Built {len(by_season)} seasons, {total_clubs} club-season squads and {total_players} squad entries.")
