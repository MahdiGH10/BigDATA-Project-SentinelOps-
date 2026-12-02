"""Run a set of scenarios, write the three datasets, their malformed variants and the manifest."""
from __future__ import annotations

import csv
import io
import json
from datetime import datetime, time, timedelta
from pathlib import Path

from .events import DATASET, FIELDS, World, baseline
from .scenarios import DURATION, INJECTORS, NAMES, SILENCED_SERVICE

FILES = {"auth": "authentication_events.csv", "network": "firewall_ids_events.jsonl", "audit": "system_audit.txt"}
BAD_LINES = {"auth": ["only,three,columns", "too,many," * 7], "network": ["{not valid json", '["an", "array"]'],
             "audit": ["garbage line that matches no pattern", "2026-13-99 ??? broken"]}


def stamp(ts: datetime) -> str:
    return ts.strftime("%Y-%m-%dT%H:%M:%SZ")


def _slot(world: World, name: str, start: datetime, end: datetime) -> datetime:
    """A start time for a scenario: recent (last 6 h), entirely in the past. Sensitive access happens at night."""
    length = timedelta(seconds=DURATION[name])
    if name == "sensitive_access":
        night = datetime.combine(end.date(), time(2, 0), tzinfo=end.tzinfo)
        if night + length > end:
            night -= timedelta(days=1)
        return max(night, start)
    earliest = max(start, end - timedelta(hours=6))
    room = int((end - length - earliest).total_seconds())
    return earliest + timedelta(seconds=world.rng.randrange(room + 1))


def build(scenarios: list[str], count: int, days: int, seed: int, end: datetime) -> tuple[list[dict], list[dict]]:
    unknown = set(scenarios) - set(NAMES)
    if unknown:
        raise ValueError(f"unknown scenario(s): {', '.join(sorted(unknown))}; choose from {', '.join(NAMES)}")
    if count < 0 or days < 1:
        raise ValueError("--count must be >= 0 and --days >= 1")
    world = World(seed)
    start = end - timedelta(days=days)
    events = baseline(world, count, start, end)
    incidents: list[dict] = []
    if "silence" in scenarios:
        gap_from = end - timedelta(hours=2)
        gap_to = gap_from + timedelta(seconds=DURATION["silence"])
        kept = [e for e in events if not (e["service"] == SILENCED_SERVICE and gap_from <= e["ts"] <= gap_to)]
        incidents.append({"type": "silence", "expected_alert": f"silence alarm: no events from {SILENCED_SERVICE}",
                          "service": SILENCED_SERVICE, "from": gap_from, "to": gap_to,
                          "events_removed": len(events) - len(kept)})
        events = kept
    for name in scenarios:
        if name in INJECTORS:
            added, incident = INJECTORS[name](world, _slot(world, name, start, end))
            events += added
            incidents.append(incident)
    if "silence" in scenarios:  # attacks must not break the silence either
        gap = next(i for i in incidents if i["type"] == "silence")
        events = [e for e in events if not (e["service"] == SILENCED_SERVICE and gap["from"] <= e["ts"] <= gap["to"])]
    events.sort(key=lambda e: e["ts"])
    return events, incidents


def record(e: dict) -> dict:
    return {**e, "ts": stamp(e["ts"])}


def render(dataset: str, events: list[dict]) -> str:
    rows = [record(e) for e in events]
    if dataset == "auth":
        buffer = io.StringIO()
        writer = csv.DictWriter(buffer, fieldnames=FIELDS, extrasaction="ignore", lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
        return buffer.getvalue()
    if dataset == "network":
        return "".join(json.dumps(r) + "\n" for r in rows)
    return "".join(f'{r["ts"]} {r["level"]} {r["service"]} {r["host_name"]} {r["action"]} {r["outcome"]} '
                   f'user={r["user"]} ip={r["src_ip"]} port={r["dst_port"]} path={r["url_path"]} msg="{r["msg"]}"\n'
                   for r in rows)


def write(out: Path, scenarios: list[str], count: int, days: int, seed: int, end: datetime) -> dict:
    events, incidents = build(scenarios, count, days, seed, end)
    out.mkdir(parents=True, exist_ok=True)
    files: dict[str, dict] = {}
    for dataset, name in FILES.items():
        subset = [e for e in events if DATASET[e["category"]] == dataset]
        (out / name).write_text(render(dataset, subset), encoding="utf-8")
        files[name] = {"events": len(subset), "malformed": 0}
        stem, ext = name.rsplit(".", 1)
        bad = f"{stem}_malformed.{ext}"
        sample = subset[:20]
        (out / bad).write_text(render(dataset, sample) + "".join(line + "\n" for line in BAD_LINES[dataset]), encoding="utf-8")
        files[bad] = {"events": len(sample), "malformed": len(BAD_LINES[dataset])}
    manifest = {"seed": seed, "scenarios": scenarios, "count": count, "days": days, "end": stamp(end), "files": files,
                "incidents": [{**i, "from": stamp(i["from"]), "to": stamp(i["to"])} for i in incidents]}
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest
