"""The state of Guard in one view: queues, workers, reviews, the AI providers and the indexes, and
how reviews ran over a period (`guard.review.metrics`).

The `guard-health` page shows `status()`. `check_failure_rate()` and `check_storage()` run every
15 minutes. They notify admins when many reviews fail, when the disk is almost full, or when GitHub
sends pushes but no pull request events: on 10 Dec a full disk stopped those, and nobody saw it for days.
"""

from typing import Any

import frappe
from frappe.utils import add_to_date, cint, now_datetime

from guard import settings
from guard.indexing.indexer import RUNNING
from guard.llm import breaker
from guard.review import metrics
from guard.utils import db, disk, notify

QUEUES = ("short", "default", "long")
STUCK_AFTER = 2  # hours an index may run before it counts as stuck
ALERT_RATE = 0.2  # failed share of the reviews in the last hour that notifies admins
ALERT_MIN = 5  # reviews in the hour before the rate counts
MISSING_INDEX_DAYS = 7  # pull request activity that makes a missing index worth a row
INTAKE_HOURS = 6  # the window of `intake`
# Pushes in the window that make no pull request event a problem. A quiet night has a few pushes.
INTAKE_MIN_PUSHES = 30
PULL_REQUEST_EVENTS = ("pull_request", "issue_comment", "pull_request_review", "pull_request_review_comment")
GB = 1024**3


@frappe.whitelist()
def status(hours: int = 24) -> dict[str, Any]:
	"""The state now, and the reviews of the last `hours` hours: one of `metrics.PERIODS`."""
	frappe.only_for(["Guard Admin", "System Manager"])
	hours = cint(hours) if cint(hours) in metrics.PERIODS else 24
	return {
		"queues": _queues(),
		"reviews": _reviews(hours=hours),
		"failures": _failures(hours=hours),
		"ai_providers": _ai_providers(),
		"indexes": _indexes(),
		"storage": storage(),
		"intake": intake(),
		"failure_rate": failure_rate(),
		"metrics": metrics.metrics(hours),
	}


@frappe.whitelist(methods=["POST"])
def close_stuck_checks(days: int = 7) -> int:
	"""Complete the checks of the last `days` days that say "Guard is reviewing" on a commit that
	no review runs on. The hourly job does the same for the last day."""
	frappe.only_for(["Guard Admin", "System Manager"])
	from guard.review.jobs import close_stuck_checks as close

	return close(min(max(cint(days), 1), 30))


def failure_rate() -> dict[str, Any]:
	"""Reviews that ended in the last hour, and the share that failed."""
	row = (
		db.dict_rows(
			"""SELECT COUNT(*) AS ended, SUM(status = 'Failed') AS failed FROM `tabCode Review`
			WHERE status IN ('Completed', 'Failed') AND source != 'local' AND completed_at > %s""",
			(add_to_date(now_datetime(), hours=-1),),
		)
		or [{}]
	)[0]
	ended, failed = int(row.get("ended") or 0), int(row.get("failed") or 0)
	return {"ended": ended, "failed": failed, "rate": round(failed / ended, 2) if ended else 0.0}


def check_failure_rate() -> None:
	"""Every 15 minutes: notify admins, at most once an hour, when many reviews fail."""
	rate = failure_rate()
	if rate["ended"] < ALERT_MIN or rate["rate"] <= ALERT_RATE:
		return
	causes = "\n".join(f"- {row['count']}: {row['cause']}" for row in _failures(hours=1)[:5])
	notify.admins(
		f"Guard: {rate['failed']} of {rate['ended']} reviews failed in the last hour",
		f"Open the Guard Health page for details.\n\n{causes}",
		key="failure-rate",
	)


def storage() -> dict[str, Any]:
	"""Free disk where Guard writes, and the size of the database and of its largest tables."""
	usage = disk.usage()
	tables = db.dict_rows(
		"""SELECT table_name AS `table`, ROUND((data_length + index_length) / %s, 1) AS gb
		FROM information_schema.tables WHERE table_schema = DATABASE()
		ORDER BY data_length + index_length DESC LIMIT 6""",
		(GB,),
	)
	database = db.scalar(
		"""SELECT ROUND(SUM(data_length + index_length) / %s, 1) FROM information_schema.tables
		WHERE table_schema = DATABASE()""",
		(GB,),
	)
	# The size of each mirror when its last index completed. `du` over the mirrors takes minutes.
	mirrors = db.scalar("SELECT ROUND(SUM(size_kb) / 1048576, 1) FROM `tabCode Repository`")
	return {
		"free_gb": usage.free_gb,
		"used_percent": usage.used_percent,
		"min_free_gb": settings.min_free_disk_gb(),
		"low": disk.low(),
		"database_gb": float(database or 0),
		"mirrors_gb": float(mirrors or 0),
		"tables": [{"table": str(row["table"]), "gb": float(row["gb"] or 0)} for row in tables],
	}


def intake() -> dict[str, Any]:
	"""Webhook deliveries of the last `INTAKE_HOURS` hours, against the 24 hours before them.

	`stalled` when pull request and comment events came before but stopped while pushes go on: the
	large bodies of those fail before they reach Guard, as on 10 Dec. Or when all deliveries stopped.
	A quiet night with only pushes is not stalled: the day before must have had pull request events.
	"""
	now = now_datetime()
	recent = _deliveries(add_to_date(now, hours=-INTAKE_HOURS), now)
	before = _deliveries(add_to_date(now, hours=-INTAKE_HOURS - 24), add_to_date(now, hours=-INTAKE_HOURS))
	pushes = recent.get("push", 0)
	pull_requests = _pull_request_events(recent)
	quiet_pull_requests = pushes >= INTAKE_MIN_PUSHES and not pull_requests and _pull_request_events(before)
	silent = not sum(recent.values()) and sum(before.values()) >= INTAKE_MIN_PUSHES
	return {
		"hours": INTAKE_HOURS,
		"push": pushes,
		"pull_request": pull_requests,
		"stalled": bool(quiet_pull_requests or silent),
	}


def _deliveries(start: Any, end: Any) -> dict[str, int]:
	rows = db.rows(
		"SELECT event, COUNT(*) FROM `tabWebhook Delivery` WHERE creation > %s AND creation <= %s GROUP BY event",
		(start, end),
	)
	return {str(event): int(count) for event, count in rows}


def _pull_request_events(counts: dict[str, int]) -> int:
	return sum(counts.get(event, 0) for event in PULL_REQUEST_EVENTS)


def check_storage() -> None:
	"""Every 15 minutes: notify admins, at most once in 6 hours, when the disk is almost full or the
	pull request events stopped."""
	if disk.low():
		usage = disk.usage()
		notify.admins(
			f"Guard: only {usage.free_gb} GB of disk is free",
			f"Guard keeps {settings.min_free_disk_gb()} GB free and does not start indexes now. "
			"Delete the indexes of repositories that nobody reviews, or set Release Idle Indexes After "
			"in Guard Settings. Deleted rows give their space back to the disk only after the weekly "
			"table rebuild. Open the Guard Health page for the largest tables.",
			key="disk-low",
			every=6 * 3600,
		)
	state = intake()
	if state["stalled"]:
		notify.admins(
			"Guard: GitHub webhook events stopped",
			f"{state['push']} pushes and {state['pull_request']} pull request or comment events arrived "
			f"in the last {state['hours']} hours, fewer than the day before. Large webhook bodies fail "
			"before they reach Guard when the disk is full: check the free disk and the proxy of the "
			"site, then redeliver the events in the GitHub App.",
			key="intake-stalled",
			every=6 * 3600,
		)


def queue_names() -> list[str]:
	"""The shared queues, and the dedicated review queues that the bench has."""
	from frappe.utils.background_jobs import get_queues_timeout

	from guard.review.jobs import REVIEW_QUEUES

	configured = get_queues_timeout()
	return [*QUEUES, *(name for name in REVIEW_QUEUES if name in configured)]


def _queues() -> list[dict[str, Any]]:
	from frappe.utils.background_jobs import get_queue, get_workers
	from rq.registry import StartedJobRegistry

	names = queue_names()
	try:
		workers = get_workers()
		rows = []
		for name in names:
			queue = get_queue(name)
			rows.append(
				{
					"queue": name,
					"queued": queue.count,
					"running": StartedJobRegistry(queue=queue).count,
					"workers": sum(1 for w in workers if queue.name in w.queue_names()),
				}
			)
		return rows
	except Exception as error:  # Redis down is itself the answer
		return [{"queue": name, "error": str(error)[:200]} for name in names]


def _reviews(hours: int = 24) -> dict[str, int]:
	rows = db.rows(
		"SELECT status, COUNT(*) FROM `tabCode Review` WHERE source != 'local' AND creation > %s GROUP BY status",
		(add_to_date(now_datetime(), hours=-hours),),
	)
	return {str(status): int(count) for status, count in rows}


def _failures(hours: int = 24) -> list[dict[str, Any]]:
	"""Failed reviews grouped by the start of their error."""
	rows = db.rows(
		"""SELECT LEFT(COALESCE(error, ''), 90) AS cause, COUNT(*) AS n FROM `tabCode Review`
		WHERE status = 'Failed' AND creation > %s GROUP BY cause ORDER BY n DESC LIMIT 10""",
		(add_to_date(now_datetime(), hours=-hours),),
	)
	return [{"cause": str(cause) or "(no error)", "count": int(n)} for cause, n in rows]


def _ai_providers() -> list[dict[str, Any]]:
	"""The breaker of each AI provider. The blank one only when it has failed: it serves no site
	that has AI providers."""
	states = [breaker.status(name) for name in breaker.known()]
	return [s for s in states if s["ai_provider"] or s["failures_in_a_row"] or s["outage_since"]]


def _indexes() -> list[dict[str, Any]]:
	"""Indexes that failed, run for too long, or that an enabled repository with recent pull requests lacks."""
	stuck = add_to_date(now_datetime(), hours=-STUCK_AFTER)
	rows = db.dict_rows(
		f"""SELECT r.full_name, i.status, i.files_processed, i.num_files, i.started_at,
			LEFT(COALESCE(i.error, ''), 200) AS error
		FROM `tabRepository Index` i JOIN `tabCode Repository` r ON r.name = i.repository
		WHERE i.status = 'failed' OR (i.status IN ({", ".join(["%s"] * len(RUNNING))}) AND i.started_at < %s)
		ORDER BY r.full_name""",
		(*RUNNING, stuck),
	)
	# Only those with recent pull requests: `purge.release_idle` leaves idle ones without an index.
	missing = db.dict_rows(
		"""SELECT r.full_name, r.index_status AS status FROM `tabCode Repository` r
		WHERE r.reviews_enabled = 1 AND IFNULL(r.default_index, '') = ''
			AND EXISTS (SELECT 1 FROM `tabPull Request` p WHERE p.repository = r.name AND p.modified > %s)""",
		(add_to_date(now_datetime(), days=-MISSING_INDEX_DAYS),),
	)
	return [*rows, *({**row, "error": "not indexed yet"} for row in missing)]
