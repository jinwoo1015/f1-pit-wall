"""Save every API answer the dashboard can ask for as static JSON, for the offline demo (npm run build:demo).

Reads only: it calls the running API (default http://localhost:8000), which reads RDS, DynamoDB and S3.
    python scripts/export_demo.py [--base URL] [--out web/demo]
"""
import argparse
import datetime as dt
import json
import pathlib
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor


def demo_path(url: str) -> str:
    """'/api/h2h/2025?a=VER&b=NOR' -> 'api/h2h/2025/a=VER_b=NOR.json'. Must match demoPath in web/src/api.ts."""
    return url[1:].replace("?", "/", 1).replace("&", "_") + ".json"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://localhost:8000")
    ap.add_argument("--out", default=str(pathlib.Path(__file__).resolve().parents[1] / "web" / "demo"))
    args = ap.parse_args()
    out = pathlib.Path(args.out)

    def get(url: str):
        try:
            with urllib.request.urlopen(args.base + url, timeout=120) as r:
                body, status = json.load(r), r.status
        except urllib.error.HTTPError as e:      # keep 4xx answers so the demo shows the same message
            body, status = json.load(e), e.code
        if status >= 400:
            body = {"__status": status, **body}
        f = out / demo_path(url)
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps(body, separators=(",", ":")))
        return body

    def get_all(urls: list[str]) -> list:
        with ThreadPoolExecutor(8) as pool:
            return list(pool.map(get, urls))

    seasons = get("/api/seasons")
    circuits = get("/api/circuits")
    weekend = get("/api/race-weekend")
    weekends = [weekend] + get_all([f"/api/race-weekend?round={r['round']}" for r in weekend["rounds"]])

    urls = [f"/api/strategy/{c['circuit_id']}?include_wet={w}" for c in circuits for w in ("false", "true")]
    for y in seasons:
        urls += [f"/api/teams?season={y}", f"/api/season/{y}", f"/api/races?season={y}"]
    for w in {w["circuit_id"]: w for w in weekends if w.get("view") == "next"}.values():   # only an upcoming race shows odds
        odds = get(f"/api/odds/{w['circuit_id']}")
        field = odds.get("field", [])
        urls += [f"/api/odds/{w['circuit_id']}?driver={f['driver_id']}&grid={g}"
                 for f in field for g in range(1, len(field) + 1)]
    get_all(urls)

    h2h, replays = [], []
    for y in seasons:
        codes = [d["driver_code"] for d in json.loads((out / demo_path(f"/api/season/{y}")).read_text())["drivers"]]
        h2h += [f"/api/h2h/{y}?a={a}&b={b}" for a in codes for b in codes]
        races = json.loads((out / demo_path(f"/api/races?season={y}")).read_text())
        replays += [f"/api/replay/{r['race_id']}" for r in races]
    get_all(h2h)
    get_all(replays)

    (out / "api" / "meta.json").write_text(json.dumps({"as_of": dt.date.today().isoformat()}))
    files = list(out.rglob("*.json"))
    print(f"{len(files)} files, {sum(f.stat().st_size for f in files) / 1e6:.1f} MB in {out}")


if __name__ == "__main__":
    assert demo_path("/api/h2h/2025?a=VER&b=NOR") == "api/h2h/2025/a=VER_b=NOR.json"
    assert demo_path("/api/seasons") == "api/seasons.json"
    main()
