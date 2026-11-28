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

# Generate nationality pools from the entire sourced player career table as well as
# the latest season squads. The careers table covers players beyond the 31 nations
# represented in the latest club-squad snapshots.
career_files = sorted(root.glob("**/career/*.parquet")) + sorted(root.glob("**/careers/*.parquet"))
career_rows = []
if career_files:
    career_paths = "[" + ",".join("'" + str(p).replace("'", "''") + "'" for p in career_files) + "]"
    cols = [r[1] for r in con.execute(f"DESCRIBE SELECT * FROM read_parquet({career_paths}, union_by_name=true)").fetchall()]
    nat_col = next((c for c in ["nationality","player_nationality","citizenship"] if c in cols), None)
    name_col = next((c for c in ["player","player_name","name"] if c in cols), None)
    pos_col = next((c for c in ["position","player_position"] if c in cols), None)
    if nat_col and name_col:
        pos_expr = f'"{pos_col}"' if pos_col else "NULL"
        career_rows = con.execute(f'SELECT DISTINCT "{name_col}", {pos_expr}, "{nat_col}" FROM read_parquet({career_paths}, union_by_name=true) WHERE "{name_col}" IS NOT NULL AND "{nat_col}" IS NOT NULL').fetchall()

# Keep exact national directory names and normalize well-known country aliases.
index_text = pathlib.Path("index.html").read_text(encoding="utf-8")
match = re.search(r"const national = \`([^\`]*)\`", index_text)
if not match:
    raise SystemExit("Could not read national-team directory for player-pool generation")
national_names = [x.strip() for x in match.group(1).split(",") if x.strip()]
aliases = {
    "ivorycoast":"cotedivoire","capeverde":"caboverde","chinesetaipei":"taiwan",
    "drc":"democraticrepublicofthecongo","drcongo":"democraticrepublicofthecongo",
    "congo":"republicofthecongo","unitedstatesofamerica":"unitedstates",
    "turkey":"turkiye","czechrepublic":"czechia","republicofireland":"ireland",
    "macao":"macau","southkorea":"korearepublic","northkorea":"koreademocraticpeoplesrepublic"
}
def country_key(value):
    k = norm(value)
    return aliases.get(k,k)

seen_by_country = {}
for season, club, player, shirt, pos, nat in rows:
    if str(season) != sorted(by_season.keys())[-1] or not player or not nat:
        continue
    entry = {"name":str(player),"position":str(pos or "MF")}
    if shirt is not None: entry["number"] = shirt
    seen_by_country.setdefault(country_key(nat),{})[norm(player)] = entry
for player, pos, nat in career_rows:
    if not player or not nat: continue
    entry = {"name":str(player),"position":str(pos or "MF")}
    seen_by_country.setdefault(country_key(nat),{}).setdefault(norm(player),entry)

national_pools = {}
for country in national_names:
    pool = list(seen_by_country.get(country_key(country),{}).values())
    pool.sort(key=lambda p: ({"GK":0,"DF":1,"MF":2,"FW":3}.get(str(p["position"]).upper(),4),p["name"]))
    if len(pool) >= 11: national_pools[country] = pool[:60]
pool_payload = {
    "season":"2026/27",
    "source":"OpenFootballBase published club squads and player career records",
    "data_type":"nationality-based player pools; not official call-up lists",
    "teams":national_pools
}
(out / "national-player-pools-2026-27.json").write_text(json.dumps(pool_payload,ensure_ascii=False,separators=(",",":")),encoding="utf-8")
print(f"Built nationality pools for {len(national_pools)} of {len(national_names)} national teams; career rows scanned: {len(career_rows)}.")

# Build a latest-known historical roster index for clubs that are absent from
# the selected season. This is a clearly labelled fallback, never presented as
# a current registration list.
def club_key(value):
    raw = unicodedata.normalize("NFD", str(value or ""))
    raw = "".join(c for c in raw if not unicodedata.combining(c))
    raw = re.sub(r"\\s+", " ", raw.lower().strip())
    special = {
        "barcelona s.c.":"barcelonasc", "barcelona sc":"barcelonasc",
        "nacional":"clubnacionaldefootball", "club nacional de football":"clubnacionaldefootball",
        "club nacional":"clubnacional", "c.d. nacional":"cdnacional", "cd nacional":"cdnacional",
        "atletico nacional":"atleticonacional",
        "al hilal":"alhilalsfc", "al hilal sfc":"alhilalsfc", "al hilal club (omdurman)":"alhilalomdurman",
        "al-hilal":"alhilalsfc", "al-hilal sfc":"alhilalsfc", "al-hilal club (omdurman)":"alhilalomdurman",
        "al ahli":"alahlisfc", "al-ahli":"alahlisfc", "al-ahli saudi fc":"alahlisfc", "al ahli saudi fc":"alahlisfc",
        "al-ittihad":"alittihad", "al ittihad":"alittihad", "al-ittihad club (jeddah)":"alittihad",
        "universidad catolica":"clubdeportivouniversidadcatolica",
        "club deportivo universidad catolica":"clubdeportivouniversidadcatolica",
        "c.d. universidad catolica (ecuador)":"cduniversidadcatolicaecuador",
        "cd universidad catolica (ecuador)":"cduniversidadcatolicaecuador",
        "liverpool":"liverpoolengland", "liverpool f.c.":"liverpoolengland",
        "liverpool f.c. (montevideo)":"liverpoolmontevideo",
        "club libertad":"clublibertad", "libertad":"clublibertad",
        "libertad f.c. (ecuador)":"libertadecuador",
        "chivas guadalajara":"deportivoguadalajara", "deportivo guadalajara":"deportivoguadalajara",
        "cd guadalajara":"cdguadalajara", "paris 13 atletico":"paris13atletico", "paris fc":"parisfc",
        "metalist 1925 kharkiv":"metalist1925kharkiv", "metalist kharkiv":"metalistkharkiv",
        "america fc":"americafc", "cf america":"cfamerica", "club america":"cfamerica",
        "al-ahli sc":"alahlisc", "al-ahli sfc":"alahlisfc"
    }
    if raw in special:
        return special[raw]
    x = re.sub(r"^\\d+\\s*\\.?\\s*", "", raw)
    x = re.sub(r"^(?:f\\.?c\\.?|a\\.?f\\.?c\\.?|s\\.?l\\.?|s\\.?c\\.?|s\\.?k\\.?|a\\.?c\\.?|a\\.?s\\.?|s\\.?s\\.?|c\\.?f\\.?|r\\.?c\\.?|u\\.?s\\.?|u\\.?c\\.?|s\\.?v\\.?|t\\.?s\\.?g\\.?|v\\.?f\\.?b\\.?|v\\.?f\\.?l\\.?|a\\.?j\\.?|r\\.?s\\.?c\\.?|b\\.?s\\.?c\\.?|f\\.?k\\.?|s\\.?f\\.?c\\.?|s\\.?e\\.?|c\\.?r\\.?|o\\.?g\\.?c\\.?|r\\.?c\\.?d\\.?|c\\.?a\\.?|ssc|acf|c\\.?d\\.?)\\s+", "", x)
    x = re.sub(r"\\s*\\([^)]*\\)\\s*$", "", x)
    x = re.sub(r"\\b(?:deportivo|olympique|sportive|stade|clube|club|football|atletico|de|di|and|the|citta|1899|1909|04|alsace|saudi|jeddah|bg|tp|sv|tsg)\\b", "", x)
    x = re.sub(r"\\b\\d+\\b", "", x)
    x = re.sub(r"\\s+(?:f\\.?c\\.?|a\\.?f\\.?c\\.?|c\\.?f\\.?|s\\.?c\\.?|a\\.?c\\.?|s\\.?k\\.?|j\\.?k\\.?|cfc|osc|kv|bc|fr|fbpa|ec|sfc|ca|football club|club)\\s*$", "", x)
    x = re.sub(r"[^a-z0-9]", "", x)
    aliases = {
        "athletic":"athleticbilbao", "lyon":"lyonnais", "rennes":"rennais",
        "strasbourg":"racingstrasbourg", "racing":"racingavellaneda",
        "corinthians":"corinthianspaulista", "lafc":"losangeles",
        "chivasguadalajara":"guadalajara", "rajacasablanca":"raja",
        "sanlorenzo":"sanlorenzoalmagro", "singaporelioncitysailors":"lioncitysailors",
        "bayernmunchen":"bayernmunich", "internazionale":"intermilan",
        "inter":"intermilan", "psg":"parissaintgermain",
        "iraklis1908thessalonikifc":"potiraklisthessaloniki",
        "iraklisthessaloniki":"potiraklisthessaloniki",
        "vita":"vitakinshasa", "almasry":"elmasry", "raja":"rajaathletic",
        "wydadcasabl":"wydadcasablanca", "stellenboschunited":"stellenbosch",
        "amazuludurban":"amazulu", "beijingsinoboguoan":"beijingguoan",
        "shanghaisipg":"shanghaiport", "shanghaigreenlandshenhua":"shanghaishenhua",
        "hangzhougreentown":"zhejiang", "shandonglunengtaishan":"shandongtaishan",
        "tianjinteda":"tianjinjinmentiger", "henanjianye":"henan",
        "omiyaardija":"rbomiyaardija", "alhilalriyad":"alhilalsfc",
        "daejeoncitizen":"daejeonhanacitizen", "jejuunited":"jeju",
        "jeonbukmotors":"jeonbukhyundaimotors", "seongnamilhwachunma":"seongnam",
        "suwonbluewings":"suwonsamsungbluewings", "ulsanhyundai":"ulsanhd"
    }
    return aliases.get(x, x)

latest_by_club = {}
for season in sorted(by_season):
    for club, players in by_season[season].items():
        latest_by_club[club] = {"season": season, "players": players}
historical_payload = {
    "source": "OpenFootballBase / Wikipedia and Wikidata",
    "note": "Latest available historical squad per club; use only when no selected-season or current-club source exists.",
    "clubs": latest_by_club
}
(out / "historical-club-squads.json").write_text(
    json.dumps(historical_payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8"
)
directory_path = pathlib.Path("clubs-directory.json")
if directory_path.exists():
    directory = json.loads(directory_path.read_text(encoding="utf-8")).get("clubs", [])
    historical_keys = {club_key(name): name for name in latest_by_club}
    transfermarkt_path = out / "transfermarkt-club-directory.json"
    transfermarkt_keys = set()
    if transfermarkt_path.exists():
        tm = json.loads(transfermarkt_path.read_text(encoding="utf-8"))
        transfermarkt_keys = {club_key(item.get("name", "")) for item in tm.get("clubs", [])}
    historical_matches = [club.get("name", "") for club in directory if club_key(club.get("name", "")) in historical_keys]
    transfermarkt_matches = [club.get("name", "") for club in directory if club_key(club.get("name", "")) in transfermarkt_keys]
    covered = [club.get("name", "") for club in directory if club_key(club.get("name", "")) in historical_keys or club_key(club.get("name", "")) in transfermarkt_keys]
    unmatched = [club.get("name", "") for club in directory if club.get("name", "") not in covered]
    report = {
        "directory_clubs": len(directory),
        "historical_openfootball_clubs": len(latest_by_club),
        "directory_clubs_matching_historical_openfootball": len(historical_matches),
        "transfermarkt_profile_clubs": len(transfermarkt_keys),
        "directory_clubs_matching_transfermarkt_profiles": len(transfermarkt_matches),
        "directory_clubs_with_any_name-matched_player_source": len(covered),
        "directory_clubs_without_name-matched_player_source": len(unmatched),
        "unmatched_clubs": unmatched
    }
    pathlib.Path("data/club-squad-coverage.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\\n", encoding="utf-8"
    )
    print(f"Historical OpenFootball fallback: {len(latest_by_club)} clubs; {len(covered)}/{len(directory)} directory clubs match a current or historical player source by Matchday club key.", flush=True)

(out / "squads-manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
print(f"Built {len(by_season)} seasons, {total_clubs} club-season squads and {total_players} squad entries.")
