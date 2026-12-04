import json
import os
import sys
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

KYIV_TZ = ZoneInfo("Europe/Kyiv")
DATA_DIR = Path("data")
VALID_STATES = {"yes", "no", "first", "second", "maybe", "mfirst", "msecond"}

# Список джерел у порядку пріоритету.
# Якщо з'явиться додаткове дзеркало у сумісному форматі — достатньо додати URL сюди.
TARGETS = {
    "kyiv-region.json": [
        "https://raw.githubusercontent.com/uapowerguardkit/outage-data-ua/main/data/kyiv-region.json",
        "https://raw.githubusercontent.com/Baskerville42/outage-data-ua/main/data/kyiv-region.json",
    ],
    "kyiv.json": [
        "https://raw.githubusercontent.com/uapowerguardkit/outage-data-ua/main/data/kyiv.json",
        "https://raw.githubusercontent.com/Baskerville42/outage-data-ua/main/data/kyiv.json",
    ],
}


def fetch_json(url: str, timeout: int = 20) -> dict | None:
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "KyivSvitlo-DataAggregator/1.0"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status != 200:
                print(f"  [WARN] {url} -> HTTP {resp.status}")
                return None
            return json.loads(resp.read().decode("utf-8"))
    except Exception as exc:
        print(f"  [WARN] {url} -> {exc}")
        return None


def epoch_to_kyiv_date(epoch_str: str) -> str | None:
    try:
        ts = int(epoch_str)
        return datetime.fromtimestamp(ts, tz=KYIV_TZ).date().isoformat()
    except (ValueError, TypeError, OSError):
        return None


def is_valid_day_map(day_obj: object) -> bool:
    """Перевіряє, що день містить хоча б одну чергу GPV з усіма 24 валідними годинами."""
    if not isinstance(day_obj, dict) or not day_obj:
        return False
    valid_queues = 0
    for key, hours in day_obj.items():
        if not isinstance(key, str) or not key.startswith("GPV"):
            continue
        if not isinstance(hours, dict):
            continue
        if all(
            isinstance(hours.get(str(h)), str)
            and hours[str(h)].strip().lower() in VALID_STATES
            for h in range(1, 25)
        ):
            valid_queues += 1
    return valid_queues > 0


def extract_valid_days(payload: dict | None, target_dates: set[str]) -> dict[str, tuple[str, dict]]:
    """Повертає {date_iso: (epoch_key, day_obj)} лише для повних валідних днів."""
    if not isinstance(payload, dict):
        return {}
    fact = payload.get("fact")
    if not isinstance(fact, dict):
        return {}
    fact_data = fact.get("data")
    if not isinstance(fact_data, dict):
        return {}

    valid: dict[str, tuple[str, dict]] = {}
    for epoch_key, day_obj in fact_data.items():
        date_iso = epoch_to_kyiv_date(epoch_key)
        if date_iso in target_dates and is_valid_day_map(day_obj):
            valid[date_iso] = (epoch_key, day_obj)
    return valid


def load_existing(path: Path) -> dict | None:
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def update_target(filename: str, urls: list[str]) -> bool:
    print(f"=== Processing {filename} ===")
    today = datetime.now(KYIV_TZ).date()
    today_iso = today.isoformat()
    tomorrow_iso = (today + timedelta(days=1)).isoformat()
    relevant_dates = {today_iso, tomorrow_iso}

    out_path = DATA_DIR / filename
    existing = load_existing(out_path)
    existing_days = extract_valid_days(existing, relevant_dates)

    chosen_payload = None
    chosen_days: dict[str, tuple[str, dict]] = {}

    for url in urls:
        candidate = fetch_json(url)
        if not candidate:
            continue
        candidate_days = extract_valid_days(candidate, relevant_dates)
        # Пріоритет: джерело, у якого є валідний графік на сьогодні
        if today_iso in candidate_days:
            chosen_payload = candidate
            chosen_days = candidate_days
            print(f"  [OK] Valid today schedule from {url} (days: {sorted(candidate_days.keys())})")
            break
        if chosen_payload is None:
            chosen_payload = candidate
            chosen_days = candidate_days

    if chosen_payload is None:
        print(f"  [SKIP] All sources failed for {filename}; keeping existing file.")
        return False

    # Захист: якщо нове джерело тимчасово втратило сьогоднішній день,
    # а в нашому файлі вже є валідний графік на сьогодні — зберігаємо його.
    merged_fact_data: dict[str, dict] = {}
    for date_iso in sorted(relevant_dates):
        if date_iso in chosen_days:
            epoch_key, day_obj = chosen_days[date_iso]
            merged_fact_data[epoch_key] = day_obj
        elif date_iso in existing_days:
            epoch_key, day_obj = existing_days[date_iso]
            merged_fact_data[epoch_key] = day_obj
            print(f"  [KEEP] Preserved cached valid schedule for {date_iso}")

    # Збираємо чистий JSON у форматі, сумісному з OutageScheduleParsers.kt
    preset = chosen_payload.get("preset")
    if not isinstance(preset, dict) and isinstance(existing, dict):
        preset = existing.get("preset", {})

    fact_meta = chosen_payload.get("fact") if isinstance(chosen_payload.get("fact"), dict) else {}
    output = {
        "fact": {
            "data": merged_fact_data,
            "update": fact_meta.get("update", ""),
            "today": fact_meta.get("today"),
        },
        "preset": preset if isinstance(preset, dict) else {},
    }

    new_text = json.dumps(output, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    old_text = out_path.read_text(encoding="utf-8") if out_path.exists() else ""

    if new_text == old_text:
        print(f"  [UNCHANGED] {filename}")
        return False

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    out_path.write_text(new_text, encoding="utf-8")
    print(f"  [UPDATED] {filename} (days: {sorted(merged_fact_data.keys())})")
    return True


def main() -> int:
    any_updated = False
    for filename, urls in TARGETS.items():
        if update_target(filename, urls):
            any_updated = True
    print(f"Done. Updated: {any_updated}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
