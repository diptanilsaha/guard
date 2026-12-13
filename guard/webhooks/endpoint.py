"""The webhook URL that GitHub calls."""

import json
from typing import Any

import frappe
from frappe import _

from guard.utils import db
from guard.webhooks import github

MAX_PAYLOAD = 2 * 1024 * 1024
KEEP_DAYS = 30  # days a delivery row stays, for the log
# Days the payload of a handled delivery stays. Only a delivery that is received or failed is read
# again. Payloads were 7 GB of 30 days of rows on 12 Dec.
KEEP_PAYLOAD_DAYS = 1
DELETE_BATCH = 2000  # rows changed in one transaction


# GitHub calls this without a session. The handler checks the webhook signature first.
@frappe.whitelist(allow_guest=True, methods=["POST"])  # nosemgrep: guest-whitelisted-method
def github_webhook(**kwargs: Any) -> dict[str, Any]:
	"""Check the signature, store the delivery, queue the handler."""
	body = frappe.request.get_data() or b""
	# HTTP header names are case-insensitive. Store them lowercased.
	headers = {key.lower(): value for key, value in frappe.request.headers.items()}
	provider = _provider(frappe.request.args.get("provider"))
	secret = frappe.get_doc("Code Provider", provider).get_password("webhook_secret", raise_exception=False)
	if not secret or not github.verify(headers, body, str(secret)):
		frappe.local.response.http_status_code = 401
		return {"ok": False, "error": "invalid signature"}
	event = github.event_name(headers)
	payload = _payload(body)
	if event != "ping" and not github.wanted(event, payload):
		return {"ok": True, "ignored": True}
	delivery = github.delivery_id(headers) or frappe.generate_hash()
	if frappe.db.exists("Webhook Delivery", {"delivery_id": delivery}):
		return {"ok": True, "duplicate": True}
	doc = frappe.get_doc(
		{
			"doctype": "Webhook Delivery",
			"code_provider": provider,
			"delivery_id": delivery,
			"event": event,
			"action": str(payload.get("action") or ""),
			"repository_full_name": (payload.get("repository") or {}).get("full_name") or "",
			"payload": body[:MAX_PAYLOAD].decode("utf-8", "replace"),
		}
	).insert(ignore_permissions=True)
	if event == "ping":
		doc.db_set("status", "Processed")
		return {"ok": True, "pong": True}
	from guard.webhooks.handler import enqueue_delivery

	enqueue_delivery(str(doc.name))
	return {"ok": True}


def _provider(name: str | None) -> str:
	if name and frappe.db.exists("Code Provider", name):
		return name
	enabled = frappe.get_all("Code Provider", filters={"enabled": 1}, pluck="name")
	if len(enabled) == 1:
		return enabled[0]
	frappe.throw(_("Add ?provider=<Code Provider> to the webhook URL."), frappe.ValidationError)
	return ""


def _payload(body: bytes) -> dict[str, Any]:
	try:
		data = json.loads(body or b"{}")
	except json.JSONDecodeError:
		return {}
	return data if isinstance(data, dict) else {}


def webhook_url(provider: str) -> str:
	from guard.settings import public_url

	return public_url(f"/api/method/guard.webhooks.endpoint.github_webhook?provider={provider}")


def cleanup_deliveries() -> None:
	"""Daily: clear the payloads of handled deliveries, and delete deliveries older than `KEEP_DAYS`.
	In batches: one statement over a month of rows holds locks for minutes."""
	_clear_payloads()
	_in_batches(
		"SELECT name FROM `tabWebhook Delivery` WHERE creation < NOW() - INTERVAL %s DAY LIMIT %s",
		(KEEP_DAYS, DELETE_BATCH),
		"DELETE FROM `tabWebhook Delivery` WHERE name IN %s",
	)


def _clear_payloads() -> None:
	"""Walk forward by `creation`, so that each batch does not read again the rows that the batches
	before it cleared. The first run clears a month of payloads."""
	since = "2000-01-01"
	while rows := db.rows(
		"""SELECT name, creation FROM `tabWebhook Delivery`
		WHERE creation >= %s AND creation < NOW() - INTERVAL %s DAY
			AND status IN ('Processed', 'Ignored') AND payload IS NOT NULL
		ORDER BY creation LIMIT %s""",
		(since, KEEP_PAYLOAD_DAYS, DELETE_BATCH),
	):
		names = tuple(str(name) for name, _creation in rows)
		db.execute("UPDATE `tabWebhook Delivery` SET payload = NULL WHERE name IN %s", (names,))
		db.commit()
		since = rows[-1][1]


def _in_batches(select: str, values: tuple, change: str) -> None:
	while names := tuple(str(name) for (name,) in db.rows(select, values)):
		db.execute(change, (names,))
		db.commit()
