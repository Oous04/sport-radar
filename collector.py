import hashlib
import json
import math
import os
import time
from datetime import datetime, timezone
from pathlib import Path

import feedparser
import requests

DATA_DIR = Path("data")
DATA_DIR.mkdir(exist_ok=True)
GEO_CACHE_FILE = DATA_DIR / "geocode_cache.json"
EVENTS_FILE = DATA_DIR / "events.json"

KNOWN_PLACES = {
    "Praha": (50.0755, 14.4378),
    "Plzeň": (49.7384, 13.3736),
    "Rokycany": (49.7428, 13.5946),
    "Brno": (49.1951, 16.6068),
    "Ostrava": (49.8209, 18.2625),
    "Nové Město na Moravě": (49.5614, 16.0742),
    "Bratislava": (48.1486, 17.1077),
    "Vídeň": (48.2082, 16.3738),
    "Vienna": (48.2082, 16.3738),
    "Linz": (48.3069, 14.2858),
    "Norimberk": (49.4521, 11.0767),
    "Nuremberg": (49.4521, 11.0767),
    "Mnichov": (48.1351, 11.5820),
    "Munich": (48.1351, 11.5820),
    "Drážďany": (51.0504, 13.7373),
    "Dresden": (51.0504, 13.7373),
    "Lipsko": (51.3397, 12.3731),
    "Leipzig": (51.3397, 12.3731),
    "London": (51.5549, -0.1084),
    "Barcelona": (41.3809, 2.1228),
    "Minneapolis": (44.9736, -93.2575),
    "San Francisco": (37.7680, -122.3877),
    "Boston": (42.3662, -71.0621),
}


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return round(2 * r * math.asin(math.sqrt(a)), 1)


def load_geo_cache() -> dict:
    if GEO_CACHE_FILE.exists():
        return json.loads(GEO_CACHE_FILE.read_text(encoding="utf-8"))
    return {}


def save_geo_cache(cache: dict) -> None:
    GEO_CACHE_FILE.write_text(json.dumps(cache, ensure_ascii=False, indent=2), encoding="utf-8")


def geocode(place: str, cache: dict) -> tuple[float | None, float | None]:
    if not place:
        return None, None
    key = place.strip()
    if key in KNOWN_PLACES:
        return KNOWN_PLACES[key]
    if key in cache:
        return cache[key][0], cache[key][1]
    try:
        resp = requests.get(
            "https://nominatim.openstreetmap.org/search",
            params={"q": key, "format": "json", "limit": 1},
            headers={"User-Agent": "CentralEuropeSportRadar/1.0"},
            timeout=10,
        )
        time.sleep(1.1)
        data = resp.json()
        if data:
            coords = (float(data[0]["lat"]), float(data[0]["lon"]))
            cache[key] = list(coords)
            return coords
    except Exception:
        pass
    cache[key] = [None, None]
    return None, None


def make_id(title: str, date_str: str, category: str) -> str:
    raw = f"{str(title).lower().strip()}|{str(date_str)[:10]}|{str(category).lower()}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12]


def extract_json_object(text: str) -> dict:
    clean = text.strip()
    if clean.startswith("```"):
        clean = clean.split("\n", 1)[1].rsplit("```", 1)[0].strip()
    start = clean.find("{")
    end = clean.rfind("}")
    if start != -1 and end != -1 and end > start:
        clean = clean[start : end + 1]
    return json.loads(clean)


def fetch_espn_clubs(config: dict, geo_cache: dict) -> list[dict]:
    events = []
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    for club in config["espn_clubs"]:
        for ep in club["endpoints"]:
            url = f"https://site.api.espn.com/apis/site/v2/sports/{ep}"
            try:
                r = requests.get(url, timeout=15)
                if r.status_code != 200:
                    continue
                payload = r.json()
                for ev in payload.get("events", []):
                    ev_date = ev.get("date") or ""
                    if not ev_date or ev_date[:10] < now_iso:
                        continue
                    comp = (ev.get("competitions") or [{}])[0]
                    venue = comp.get("venue") or {}
                    addr = venue.get("address") or {}
                    city = addr.get("city") or ""
                    country = addr.get("country") or ""
                    place_str = ", ".join(p for p in [city, country] if p) or venue.get("fullName") or ""
                    lat, lon = geocode(place_str, geo_cache)
                    events.append({
                        "title": ev.get("name") or club["name"],
                        "date": ev_date,
                        "category": "Klub",
                        "sport": club["sport"],
                        "team_or_tag": club["name"],
                        "venue": venue.get("fullName") or place_str or "Upřesněno",
                        "city": city or place_str,
                        "lat": lat,
                        "lon": lon,
                        "importance": 4,
                        "source": "ESPN",
                        "url": (ev.get("links") or [{}])[0].get("href", ""),
                    })
            except Exception as exc:
                print(f"[ESPN] Chyba u {club['name']}: {exc}")
    return events


def fetch_czech_clubs(config: dict, geo_cache: dict) -> list[dict]:
    events = []
    for club in config["czech_clubs"]:
        try:
            s = requests.get(
                "https://www.thesportsdb.com/api/v1/json/3/searchteams.php",
                params={"t": club["thesportsdb_query"]},
                timeout=15,
            ).json()
            teams = s.get("teams") or []
            if not teams:
                continue
            team_id = teams[0]["idTeam"]
            nxt = requests.get(
                "https://www.thesportsdb.com/api/v1/json/3/eventsnext.php",
                params={"id": team_id},
                timeout=15,
            ).json()
            for ev in nxt.get("events") or []:
                date_part = ev.get("dateEvent") or ""
                if not date_part:
                    continue
                time_part = ev.get("strTime") or "18:00:00"
                date_str = f"{date_part}T{time_part}Z"
                venue = ev.get("strVenue") or "Plzeň"
                city = ev.get("strCity") or ("Plzeň" if "Plzen" in (ev.get("strHomeTeam") or "") else "")
                lat, lon = geocode(city or venue, geo_cache)
                events.append({
                    "title": ev.get("strEvent") or club["name"],
                    "date": date_str,
                    "category": "Český klub",
                    "sport": club["sport"],
                    "team_or_tag": club["name"],
                    "venue": venue,
                    "city": city or venue,
                    "lat": lat,
                    "lon": lon,
                    "importance": 5,
                    "source": "TheSportsDB",
                    "url": "",
                })
        except Exception as exc:
            print(f"[CZ Klub] Chyba u {club['name']}: {exc}")
    return events


def fetch_ai_national_teams_from_rss(config: dict, geo_cache: dict) -> list[dict]:
    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        print("[Gemini AI] Přeskočeno – chybí GEMINI_API_KEY.")
        return []

    model = config.get("gemini_model", "gemini-3.5-flash-lite")
    articles = []
    for feed_url in config["rss_feeds"]:
        parsed = feedparser.parse(feed_url)
        for entry in parsed.entries[:25]:
            articles.append({
                "title": entry.get("title", ""),
                "summary": entry.get("summary", "")[:300],
                "link": entry.get("link", ""),
            })

    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    rules = "\n".join(f"- {r}" for r in config["national_teams_rules"])
    prompt = f"""Jsi sportovní analytik. Dnešní datum je {today}.
Z přiložených zpráv vyber POUZE nadcházející (od {today} dále) konkrétní zápasy, kvalifikace nebo turnaje, které přesně splňují některé z těchto pravidel:
{rules}

Pravidla extrakce:
1. Zahrň jen akce, u kterých je známo alespoň přibližné budoucí datum (YYYY-MM-DD).
2. Přísně dodržuj omezení kategorií (u hokeje U18 jen MS a Hlinka Gretzky Cup; u fotbalu U15-U19 jen EURO, MS a kvalifikace).
3. Vrať výhradně platný JSON objekt se strukturou {{"events": [...]}}.
Každá položka musí mít pole:
"title" (název akce v češtině), "date" (ISO YYYY-MM-DD nebo YYYY-MM-DDTHH:MM:SSZ),
"category" ("Reprezentace" | "Český klub" | "Hala / Aréna" | "Velký turnaj"), "sport" (název sportu),
"team_or_tag" (např. "Česko U20 hokej"), "venue" (hala/stadion nebo město),
"city" (město a stát pro geokódování, např. "Praha, Czechia"), "importance" (1-5), "url" (odkaz ze zprávy).

Zprávy:
{json.dumps(articles, ensure_ascii=False)}
"""
    try:
        resp = requests.post(
            f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}",
            json={
                "contents": [{"parts": [{"text": prompt}]}],
                "generationConfig": {"responseMimeType": "application/json"},
            },
            timeout=60,
        )
        body = resp.json()
        if "candidates" not in body:
            print(f"[Gemini AI] Neočekávaná odpověď API: {body}")
            return []
        text = "".join(p.get("text", "") for p in body["candidates"][0]["content"]["parts"])
        extracted = extract_json_object(text).get("events", [])
        out = []
        for ev in extracted:
            lat, lon = geocode(ev.get("city") or ev.get("venue", ""), geo_cache)
            ev["lat"], ev["lon"] = lat, lon
            ev["source"] = "RSS + Gemini AI"
            out.append(ev)
        return out
    except Exception as exc:
        print(f"[Gemini AI] Chyba: {exc}")
        return []


def fetch_ai_for_date_range(config: dict, geo_cache: dict, date_from: str, date_to: str) -> list[dict]:
    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        print("[Gemini Hledání] Přeskočeno – chybí GEMINI_API_KEY.")
        return []

    model = config.get("gemini_model", "gemini-3.5-flash-lite")
    rules = "\n".join(f"- {r}" for r in config["national_teams_rules"])
    clubs = ", ".join([c["name"] for c in config["espn_clubs"] + config["czech_clubs"]])
    period_text = f"dne {date_from}" if date_from == date_to else f"v intervalu od {date_from} do {date_to}"

    prompt = f"""Jsi sportovní a kulturní vyhledávač. Pomocí vyhledávání na internetu najdi reálné potvrzené akce konané {period_text}.

Sledovaná pravidla a okruhy:
{rules}
- Sledované kluby: {clubs}

Pravidla:
1. Uváděj POUZE skutečně ověřené události, které se konají v rozmezí {date_from} až {date_to}. Nic si nevymýšlej.
2. Zahrň významné sportovní turnaje, zápasy sledovaných reprezentací a klubů, a velké akce v halách v ČR, Bratislavě, Vídni, Linzi, Norimberku, Mnichově, Drážďanech a Lipsku.
3. Vrať VÝHRADNĚ čistý platný JSON objekt (bez dalšího textu okolo) se strukturou {{"events": [...]}}.
Každá položka musí mít pole:
"title" (název akce v češtině), "date" (ISO YYYY-MM-DD nebo YYYY-MM-DDTHH:MM:SSZ),
"category" ("Reprezentace" | "Český klub" | "Klub" | "Hala / Aréna" | "Velký turnaj"), "sport" (název sportu nebo "Kultura / Show"),
"team_or_tag" (tým nebo aréna), "venue" (hala/stadion),
"city" (město a stát pro geokódování, např. "Praha, Czechia"), "importance" (1-5), "url" (zdrojový odkaz nebo "").
"""
    try:
        resp = requests.post(
            f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}",
            json={
                "contents": [{"parts": [{"text": prompt}]}],
                "tools": [{"google_search": {}}],
            },
            timeout=90,
        )
        body = resp.json()
        if "candidates" not in body:
            print(f"[Gemini Hledání] Neočekávaná odpověď API: {body}")
            return []
        text = "".join(p.get("text", "") for p in body["candidates"][0]["content"]["parts"])
        extracted = extract_json_object(text).get("events", [])
        out = []
        for ev in extracted:
            ev_day = str(ev.get("date", ""))[:10]
            if not ev_day or ev_day < date_from or ev_day > date_to:
                continue
            lat, lon = geocode(ev.get("city") or ev.get("venue", ""), geo_cache)
            ev["lat"], ev["lon"] = lat, lon
            ev["source"] = f"Vyhledávání ({date_from} až {date_to})"
            out.append(ev)
        print(f"[Gemini Hledání] Nalezeno {len(out)} akcí pro termín {date_from} až {date_to}.")
        return out
    except Exception as exc:
        print(f"[Gemini Hledání] Chyba: {exc}")
        return []


def enrich_and_deduplicate(raw_events: list[dict], config: dict) -> list[dict]:
    center = config["region_center"]
    home = config["home"]
    dedup = {}

    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    if EVENTS_FILE.exists():
        old = json.loads(EVENTS_FILE.read_text(encoding="utf-8")).get("events", [])
        for ev in old:
            if (ev.get("date") or "")[:10] >= today:
                dedup[ev["id"]] = ev

    for ev in raw_events:
        if not ev.get("date") or str(ev["date"])[:10] < today:
            continue
        eid = make_id(ev.get("title", ""), ev["date"], ev.get("category", ""))
        lat, lon = ev.get("lat"), ev.get("lon")
        if lat is not None and lon is not None:
            dist_center = haversine_km(center["lat"], center["lon"], lat, lon)
            dist_home = haversine_km(home["lat"], home["lon"], lat, lon)
            in_radius = dist_center <= center["radius_km"]
        else:
            dist_center, dist_home, in_radius = None, None, False

        ev.update({
            "id": eid,
            "distance_center_km": dist_center,
            "distance_home_km": dist_home,
            "in_radius": in_radius,
        })
        dedup[eid] = ev

    return sorted(dedup.values(), key=lambda x: str(x.get("date", "")))


def main() -> None:
    config = json.loads(Path("config.json").read_text(encoding="utf-8"))
    geo_cache = load_geo_cache()

    date_from = os.getenv("SEARCH_DATE_FROM", "").strip()
    date_to = os.getenv("SEARCH_DATE_TO", "").strip()

    all_events = []
    if date_from:
        if not date_to:
            date_to = date_from
        print(f"Spouštím cílené vyhledávání pro termín {date_from} až {date_to}...")
        all_events.extend(fetch_ai_for_date_range(config, geo_cache, date_from, date_to))
    else:
        all_events.extend(fetch_espn_clubs(config, geo_cache))
        all_events.extend(fetch_czech_clubs(config, geo_cache))
        all_events.extend(fetch_ai_national_teams_from_rss(config, geo_cache))

    final_events = enrich_and_deduplicate(all_events, config)
    save_geo_cache(geo_cache)

    output = {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "region_center": config["region_center"],
        "home": config["home"],
        "events": final_events,
    }
    EVENTS_FILE.write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Hotovo: celkem uloženo {len(final_events)} akcí do {EVENTS_FILE}.")


if __name__ == "__main__":
    main()
