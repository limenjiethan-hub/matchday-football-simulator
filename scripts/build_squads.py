#!/usr/bin/env python3
"""Build season-partitioned club squad indexes from every OpenFootballBase release season.

Source data is Wikipedia/Wikidata-derived. Missing squads remain missing; this
script never fills gaps with inferred player names or fabricated ratings.
"""
import json, os, pathlib, tarfile, urllib.request
import duckdb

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

(out / "squads-manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
print(f"Built {len(by_season)} seasons, {total_clubs} club-season squads and {total_players} squad entries.")
