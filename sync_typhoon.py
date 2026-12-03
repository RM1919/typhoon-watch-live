"""Build the Pages snapshot from the public Zhejiang water-resources typhoon feed."""

import argparse
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
from time import sleep
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


SOURCE = "https://typhoon.slt.zj.gov.cn/"
BEIJING = timezone(timedelta(hours=8))
DATA_TAG = '<script id="typhoon-data" type="application/json">null</script>'
MAX_BYTES = 12 * 1024 * 1024


def fetch(endpoint):
    request = Request(
        f"{SOURCE}Api/{endpoint}",
        headers={"Accept": "application/json", "User-Agent": "CoastalTyphoonWatch/1.0"},
    )
    for attempt in range(3):
        try:
            with urlopen(request, timeout=12) as response:
                data = response.read(MAX_BYTES + 1)
                if len(data) > MAX_BYTES:
                    raise ValueError(f"Oversized response: {endpoint}")
                return json.loads(data)
        except (HTTPError, URLError, TimeoutError) as error:
            if attempt == 2 or (isinstance(error, HTTPError) and error.code not in {408, 429, 500, 502, 503, 504}):
                raise
            sleep(2 ** attempt)


def observation_time(value):
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=BEIJING)
    return parsed.astimezone(BEIJING).isoformat(timespec="seconds")


def number(value, minimum, maximum):
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if minimum <= result <= maximum else None


def storm_id(record):
    if not isinstance(record, dict) or not re.fullmatch(r"\d{6,8}", str(record.get("tfid", ""))):
        raise ValueError("Invalid Zhejiang typhoon ID")
    return str(record["tfid"])


def normalized_point(record):
    longitude = number(record.get("lng"), -180, 360)
    latitude = number(record.get("lat"), -90, 90)
    if longitude is None or latitude is None or not record.get("time"):
        raise ValueError("Track point lacks a valid position or time")
    return [
        observation_time(record["time"]),
        round((longitude + 180) % 360 - 180, 5),
        latitude,
        number(record.get("power"), 0, 30),
    ]


def point_list(records):
    if not isinstance(records, list):
        raise ValueError("Invalid track point list")
    indexed = {}
    for record in records:
        point = normalized_point(record)
        indexed[point[0]] = (record, point)
    return [indexed[key] for key in sorted(indexed)]


def forecast_from(record, newest_time):
    for agency in record.get("forecast") or []:
        if agency.get("tm") != "中国":
            continue
        items = point_list(agency.get("forecastpoints"))
        future = [(raw, point) for raw, point in items if point[0] > newest_time]
        if future:
            issue = future[0][0].get("ybsj") or newest_time
            return [point for _, point in future], observation_time(issue), agency["tm"]
    return [], None, None


def normalize_storm(record, active):
    items = point_list(record.get("points"))
    identifier = storm_id(record)
    if not items:
        raise ValueError(f"Empty observation track: {identifier}")
    recent, newest = items[-1]
    forecast, issued, agency = forecast_from(recent, newest[0]) if active else ([], None, None)
    return {
        "id": identifier,
        "name": record.get("name") or record.get("enname") or "未命名热带气旋",
        "active": active,
        "intensity": recent.get("strong") or "",
        "direction": recent.get("movedirection") or "",
        "speed": number(recent.get("movespeed"), 0, 300),
        "wind": number(recent.get("speed"), 0, 150),
        "observed": [point for _, point in items],
        "forecast": forecast,
        "forecastIssuedAt": issued,
        "forecastAgency": agency,
    }


def list_feed(endpoint):
    rows = fetch(endpoint)
    if not isinstance(rows, list):
        raise ValueError(f"Expected a JSON array: {endpoint}")
    return rows


def detail(identifier, active):
    data = fetch(f"TyphoonInfo/{identifier}")
    if storm_id(data) != identifier or str(data.get("isactive")) != str(int(active)):
        raise ValueError(f"Inconsistent typhoon detail or activity status: {identifier}")
    return normalize_storm(data, active)


def get_snapshot():
    active_ids = list(dict.fromkeys(storm_id(row) for row in list_feed("TyhoonActivity")))
    storms = [detail(identifier, True) for identifier in active_ids]
    if not storms:
        year = datetime.now(BEIJING).year
        for candidate_year in (year, year - 1):
            archived = [row for row in list_feed(f"TyphoonList/{candidate_year}") if str(row.get("isactive")) == "0"]
            if archived:
                last_finished = max(archived, key=lambda row: row.get("endtime") or row.get("starttime") or "")
                storms = [detail(storm_id(last_finished), False)]
                break
    return {
        "schemaVersion": 1,
        "source": SOURCE,
        "checkedAt": datetime.now(BEIJING).isoformat(timespec="seconds"),
        "activeCount": len(active_ids),
        "storms": storms,
    }


def write_site(directory, snapshot):
    template = Path(__file__).with_name("index.html").read_text(encoding="utf-8")
    if template.count(DATA_TAG) != 1:
        raise ValueError("HTML template must contain one empty typhoon data element")
    json_text = json.dumps(snapshot, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    safe_json = json_text.replace("<", "\\u003c")
    document = template.replace(DATA_TAG, DATA_TAG.replace(">null<", f">{safe_json}<"))
    directory.mkdir(parents=True, exist_ok=True)
    artifacts = {"index.html": document, "typhoon.json": json_text + "\n"}
    for name, content in artifacts.items():
        temporary = directory / f"{name}.tmp"
        temporary.write_text(content, encoding="utf-8", newline="\n")
        temporary.replace(directory / name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--publish-dir", type=Path, default=Path("_site"))
    args = parser.parse_args()
    snapshot = get_snapshot()
    write_site(args.publish_dir, snapshot)
    print(f"Source checked {snapshot['checkedAt']}. Active: {snapshot['activeCount']}. Routes published: {len(snapshot['storms'])}.")


if __name__ == "__main__":
    main()
