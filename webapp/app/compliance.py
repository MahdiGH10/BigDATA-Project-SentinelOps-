"""Monthly aggregate security report for operators."""
import json
import re
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

import click
from elasticsearch import ApiError, TransportError
from flask.cli import with_appcontext
from pymongo.errors import PyMongoError

from .extensions import es, mongo

EVENT_FILTERS = {
    "authentication_success": {"bool": {"filter": [
        {"term": {"event.category": "authentication"}}, {"term": {"event.outcome": "success"}},
    ]}},
    "authentication_failure": {"bool": {"filter": [
        {"term": {"event.category": "authentication"}}, {"term": {"event.outcome": "failure"}},
    ]}},
    "sensitive_resource_access": {"terms": {"event.category": ["file", "database"]}},
    "administrative_actions": {"terms": {"event.category": ["iam", "configuration"]}},
}


def month_bounds(month: str) -> tuple[datetime, datetime]:
    if not re.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2])", month):
        raise ValueError("Expected a month in YYYY-MM format")
    start = datetime.fromisoformat(month + "-01").replace(tzinfo=UTC)
    if start.month == 12:
        return start, start.replace(year=start.year + 1, month=1)
    return start, start.replace(month=start.month + 1)


def build_report(start: datetime, end: datetime) -> dict[str, Any]:
    result = es().search(
        index="security-logs-*",
        size=0,
        allow_partial_search_results=False,
        query={"range": {"@timestamp": {"gte": start.isoformat(), "lt": end.isoformat()}}},
        aggregations={"security_counts": {"filters": {"filters": EVENT_FILTERS}}},
    )
    if result.get("timed_out"):
        raise RuntimeError("Elasticsearch timed out calculating the monthly counts")
    buckets: Mapping[str, dict] = result["aggregations"]["security_counts"]["buckets"]
    incidents = mongo()["incidents"].aggregate([
        {"$match": {"created_at": {"$gte": start, "$lt": end}}},
        {"$group": {"_id": "$severity", "count": {"$sum": 1}}},
    ])
    return {
        "start_utc": start.isoformat(),
        "end_utc_exclusive": end.isoformat(),
        "events": {key: buckets[key]["doc_count"] for key in EVENT_FILTERS},
        "incidents_by_severity": {bucket["_id"] or "unknown": bucket["count"] for bucket in incidents},
    }


@click.command("compliance-report")
@click.argument("month")
@with_appcontext
def compliance_report(month: str) -> None:
    """Generate a JSON report for MONTH (YYYY-MM)."""
    try:
        start, end = month_bounds(month)
    except ValueError as exc:
        raise click.BadParameter("Expected a valid month in YYYY-MM format", param_hint="MONTH") from exc
    try:
        report = build_report(start, end)
    except (ApiError, TransportError, PyMongoError, RuntimeError) as exc:
        raise click.ClickException("Could not read complete Elasticsearch and MongoDB data") from exc
    click.echo(json.dumps(report, indent=2, sort_keys=True))
