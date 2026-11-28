#!/usr/bin/env python3
"""Build a compact browser-ready 2026/27 squad index from OpenFootballBase."""
import json, os, pathlib, tarfile, urllib.request
import duckdb

TAG = os.environ.get("OFB_TAG", "data-1.26.0")
URL = f"https://github.com/florentfougeres/OpenFootballBase-Data/releases/download/{TAG}/openfootballbase-data.tar.gz"
archive = pathlib.Path("/tmp/ofb-data.tar.gz")
urllib.request.urlretrieve(URL, archive)
root = pathlib.Path("/tmp/ofb-data")
root.mkdir(exist_ok=True)
with tarfile.open(archive, "r:gz") as tf:
    tf.extractall(root, filter="data")
files = list(root.glob("**/squad/2026-27*.parquet"))
if not files:
    files = list(root.glob("**/squad/2025-26*.parquet"))
if not files:
    raise SystemExit("No current-season squad Parquet found in release")
con = duckdb.connect()
paths = [str(p).replace("'", "''") for p in files]
sql_paths = "[" + ",".join("'" + p + "'" for p in paths) + "]"
rows = con.execute(f"""
 SELECT club, player, shirt_number, position, nationality
 FROM read_parquet({sql_paths}, union_by_name=true)
 WHERE player IS NOT NULL AND trim(player) <> ''
 ORDER BY club, shirt_number NULLS LAST, player
""").fetchall()
squads = {}
for club, player, shirt, pos, nat in rows:
    squad = squads.setdefault(club, [])
    entry = {"name": player}
    if shirt is not None: entry["number"] = shirt
    if pos: entry["position"] = pos
    if nat: entry["nationality"] = nat
    squad.append(entry)
out = pathlib.Path("data")
out.mkdir(exist_ok=True)
payload = {"season": "2026/27" if "2026-27" in str(files[0]) else "2025/26",
           "source": "OpenFootballBase / Wikipedia and Wikidata",
           "source_release": TAG, "clubs": squads}
target = out / "squads-2026-27.json"
target.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
print(f"Wrote {len(squads)} clubs and {sum(map(len,squads.values()))} players to {target} ({target.stat().st_size} bytes)")
