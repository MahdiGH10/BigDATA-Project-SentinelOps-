"""python -m simulator list | generate | stream"""
from __future__ import annotations

import argparse
import logging
import sys
from datetime import UTC, datetime
from pathlib import Path

from . import output, scenarios, stream

log = logging.getLogger("simulator")


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stdout)
    parser = argparse.ArgumentParser(prog="simulator", description="Fictional Scenario C security logs")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list", help="show the scenarios")
    for name in ("generate", "stream"):
        p = sub.add_parser(name)
        p.add_argument("--scenario", default="baseline", help="comma-separated; see 'list'")
        p.add_argument("--seed", type=int, default=42)
    gen, live = sub.choices["generate"], sub.choices["stream"]
    gen.add_argument("--count", type=int, default=2000, help="baseline events (attacks are added)")
    gen.add_argument("--days", type=int, default=7)
    gen.add_argument("--end", help="ISO date-time of the newest event (default: now)")
    gen.add_argument("--out", type=Path, default=Path("data/sim"))
    live.add_argument("--host", default="logstash")
    live.add_argument("--port", type=int, default=5044)
    live.add_argument("--bootstrap-servers", help="publish to Kafka instead of the TCP input")
    live.add_argument("--rate", type=float, default=5)
    live.add_argument("--duration", type=float, help="maximum runtime in seconds")
    live.add_argument("--count", type=int, help="maximum number of events sent")
    args = parser.parse_args(argv)

    if args.command == "list":
        for name in scenarios.NAMES:
            log.info("%-18s %s", name, scenarios.DESCRIPTIONS[name])
        return 0
    chosen = [s.strip() for s in args.scenario.split(",") if s.strip()]
    try:
        unknown = set(chosen) - set(scenarios.NAMES)
        if unknown:
            raise ValueError(f"unknown scenario(s): {', '.join(sorted(unknown))}")
        if args.command == "stream":
            stream.run(args.host, args.port, chosen, args.rate, args.duration, args.seed,
                       count=args.count, bootstrap=args.bootstrap_servers)
            return 0
        end = (datetime.fromisoformat(args.end) if args.end else datetime.now(UTC)).replace(microsecond=0)
        end = end if end.tzinfo else end.replace(tzinfo=UTC)
        if end > datetime.now(UTC):
            raise ValueError("--end must not be in the future")
        manifest = output.write(args.out, chosen, args.count, args.days, args.seed, end.astimezone(UTC))
    except (ValueError, OSError) as exc:
        log.error("error: %s", exc)
        return 2
    for name, info in manifest["files"].items():
        log.info("%-40s %6d events %d malformed", name, info["events"], info["malformed"])
    for incident in manifest["incidents"]:
        log.info("planted %-18s expect: %s", incident["type"], incident["expected_alert"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
