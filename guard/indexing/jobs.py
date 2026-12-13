"""Background jobs for indexing."""

from typing import Any, cast

import frappe
from frappe.utils import now_datetime, time_diff_in_seconds

from guard.git.repository import store_for
from guard.indexing.indexer import (
	DELETING,
	DROPPING,
	FAILED_FOR,
	RUNNING,
	IndexBusy,
	Indexer,
	IndexFailed,
	recent_failure,
)
from guard.indexing.vectors import VectorRow, VectorStore
from guard.llm.embeddings import Embedder
from guard.utils import cache, db, disk
from guard.utils.disk import DiskLow

RETRY_MAX = 24 * 3600  # seconds: the longest wait before catch-up runs a failed index again
RETRY_KEY = "guard:index-retries:{}"  # how many times catch-up ran a failed index again

# Seconds for a rebuild of the vector table: 400,000 rows of 1,024 dimensions with an HNSW index.
COMPACT_TIMEOUT = 6 * 3600


def index_for(repository: str, branch: str | None = None, auto: bool = False) -> str:
	"""The Repository Index of a branch, created when missing. `auto` marks a new index that
	`index_branches` asks for: Guard drops it when the setting no longer lists the branch."""
	branch = branch or db.value("Code Repository", repository, "default_branch") or "main"
	name = db.value("Repository Index", {"repository": repository, "branch": branch}, "name")
	if name:
		return str(name)
	doc = frappe.get_doc(
		{"doctype": "Repository Index", "repository": repository, "branch": branch, "auto": int(auto)}
	)
	doc.insert(ignore_permissions=True)
	return str(doc.name)


def enqueue_index(repository: str, branch: str | None = None, full: bool = False, now: bool = False) -> str:
	index = index_for(repository, branch)
	# Keep a running status. It is a run in progress, or one that died and needs a full run.
	if db.value("Repository Index", index, "status") not in RUNNING:
		frappe.db.set_value("Repository Index", index, "status", "submitted")
	if branch is None or branch == db.value("Code Repository", repository, "default_branch"):
		frappe.db.set_value("Code Repository", repository, "index_status", "Queued")
		from guard.knowledge.builder import repository_changed

		repository_changed(repository)
	frappe.enqueue(
		"guard.indexing.jobs.run_index",
		queue="long",
		timeout=7200,
		job_id=f"guard-index-{index}",
		deduplicate=True,
		enqueue_after_commit=True,
		now=now or bool(frappe.flags.in_test),
		index=index,
		full=full,
	)
	return index


def run_index(index: str, full: bool = False) -> None:
	repository = db.value("Repository Index", index, "repository")
	if not repository:
		return  # `branches.drop_index` dropped the index after the job was queued.
	if disk.low():
		# Guard Health and `check_storage` tell the admins. The next push or catch-up queues it again.
		frappe.logger("guard").warning(f"{repository}: did not index {index}, the disk is almost full")
		_undo_submit(index, repository)
		return
	if db.value("Code Repository", repository, "default_branch") == db.value(
		"Repository Index", index, "branch"
	):
		frappe.db.set_value("Code Repository", repository, "index_status", "Indexing")
		db.commit()
	try:
		Indexer(index, full=full).run()
	except IndexBusy:
		# Another job is indexing the branch now. The next push indexes it again.
		return
	except DiskLow:
		return  # The disk filled up since the check above.
	except frappe.DoesNotExistError:
		if frappe.db.exists("Repository Index", index):
			raise
		# Dropped while the job started. Only a branch index can be dropped.
		frappe.clear_last_message()


def catch_up() -> None:
	"""Every hour: index again each default branch whose head moved past its index. Then do the
	same for the other indexed branches, and drop those that are not wanted (`branches.catch_up`).

	A push to the default branch queues an index, but a lost or ignored delivery does not. On 26 Oct
	a deploy lost the deliveries of an hour, and the index of grove stayed 2 commits behind. Reviews
	do not repair it: `ensure_fresh` takes any completed index.
	"""
	_catch_up_default()
	from guard.indexing import branches

	branches.catch_up()


def _undo_submit(index: str, repository: str) -> None:
	"""Put back the status that `enqueue_index` replaced with `submitted`. A completed index has a
	sha and no error: reviews use it again. Else the index failed, and `catch_up` tries again later.
	Without this, the index stays `submitted`, and nothing runs or uses it again."""
	row = db.values("Repository Index", index, ("sha", "error", "branch")) or {}
	restored = "completed" if row.get("sha") and not row.get("error") else "failed"
	values: dict[str, Any] = {"status": restored}
	if restored == "failed":
		values |= {"error": row.get("error") or "The disk is almost full.", "completed_at": now_datetime()}
	# One statement with the status in its filter: a run that started meanwhile keeps its status.
	frappe.db.set_value("Repository Index", {"name": index, "status": "submitted"}, cast(Any, values))
	if row.get("branch") != db.value("Code Repository", repository, "default_branch"):
		return
	if db.value("Code Repository", repository, "index_status") == "Queued":
		status = "Indexed" if restored == "completed" else "Failed"
		frappe.db.set_value("Code Repository", repository, "index_status", status)


def _catch_up_default() -> None:
	"""Queue a run of each default index that is behind its branch, and of each that failed.

	Nothing else runs a failed index again before the next push: on 12 Dec the indexes of 33
	repositories failed on a full disk and stayed failed for days. A failed index waits `FAILED_FOR`
	after its last run, and twice as long after each retry, up to `RETRY_MAX`: a run that fails each
	time is a full index. It does not wait on an index that a drop or a purge is deleting.
	"""
	rows = db.dict_rows(
		"""SELECT r.name, r.default_branch, r.default_index, i.name AS idx, i.sha, i.status,
			i.completed_at FROM `tabCode Repository` r
		JOIN `tabRepository Index` i ON i.repository = r.name AND i.branch = r.default_branch
		WHERE (i.status = 'completed' AND i.name = r.default_index AND IFNULL(i.sha, '') != '')
			OR (i.status = 'failed' AND IFNULL(i.error, '') NOT IN %s)""",
		((DROPPING, DELETING),),
	)
	# On a full disk a fetch makes it worse, and the run stops at once.
	retry = not disk.low()
	for row in rows:
		repository, branch, index = str(row["name"]), str(row["default_branch"]), str(row["idx"])
		failed = row["status"] == "failed"
		if failed and not (retry and _retry_due(index, row["completed_at"])):
			continue
		try:
			if not frappe.db.exists("Repository Index", index):
				continue  # A purge deleted it since the read above.
			store = store_for(repository)
			store.fetch_branches(branch)
			head = store.rev_parse(f"refs/heads/{branch}")
		except Exception as error:
			# Also a provider error, for example a lost token: the other repositories go on.
			db.rollback()
			if failed:
				# The index shows the error already. An Error Log each time adds nothing.
				frappe.logger("guard").warning(f"{repository}: catch-up could not fetch {branch}: {error}")
			else:
				frappe.log_error(str(error), f"Guard index catch-up: {repository}")
			continue
		if failed:
			cache.set(RETRY_KEY.format(index), _retries(index) + 1, ttl=2 * RETRY_MAX)
			enqueue_index(repository)
		elif head != row["sha"]:
			enqueue_index(repository)
		db.commit()


def _retry_due(index: str, completed_at: Any) -> bool:
	if not completed_at:
		return True
	wait = min(FAILED_FOR * 2 ** _retries(index), RETRY_MAX)
	return time_diff_in_seconds(now_datetime(), completed_at) >= wait


def _retries(index: str) -> int:
	return int(cache.get(RETRY_KEY.format(index)) or 0)


def ensure_fresh(
	repository: str, sha: str | None = None, refresh: bool = True, branch: str | None = None
) -> str:
	"""Make the index of `branch` (by default the default branch) cover `sha`, or any commit when
	`sha` is None. Run inline. The first call for a branch makes a full index.

	Raise IndexBusy when another job is indexing it now, and IndexFailed when the run fails or
	failed in the last hour. With `refresh` False, do not index: raise IndexFailed when the index is
	not ready.
	"""
	index = index_for(repository, branch)
	row = db.values("Repository Index", index, ("status", "sha"))
	if row and row["status"] == "completed" and (sha is None or row["sha"] == sha):
		return index
	if not refresh:
		raise IndexFailed("the index is not ready, and Guard does not index while an AI provider is down")
	if error := recent_failure(index):
		raise IndexFailed(error)
	try:
		Indexer(index).run()
	except IndexBusy:
		raise
	except Exception as error:
		raise IndexFailed(str(error)) from error
	return index


def reembed_all() -> None:
	"""Embed every chunk again, after the embedding model or dimension changed."""
	embedder = Embedder()
	store = VectorStore()
	last = ""
	while True:
		rows = db.rows(
			"SELECT name, repository, content FROM `tabCode Chunk` WHERE name > %s ORDER BY name LIMIT 256",
			(last,),
		)
		if not rows:
			break
		vectors = embedder.embed([row[2] or "" for row in rows])
		store.upsert(
			[VectorRow(row[0], "chunk", row[0], row[1], v) for row, v in zip(rows, vectors, strict=True)]
		)
		last = rows[-1][0]
		db.commit()
		# `branches.drop_index` can delete chunks between the read and the upsert above. Read again
		# after the commit, in a new snapshot, and delete the vectors of the chunks that are gone.
		refs = tuple(row[0] for row in rows)
		kept = {r[0] for r in db.rows("SELECT name FROM `tabCode Chunk` WHERE name IN %s", (refs,))}
		if gone := [ref for ref in refs if ref not in kept]:
			store.delete_refs("chunk", gone)
			db.commit()


def compact_vectors() -> None:
	"""Weekly: queue a rebuild of the vector table. See `VectorStore.compact`."""
	frappe.enqueue(
		"guard.indexing.jobs.run_compact_vectors",
		queue="long",
		timeout=COMPACT_TIMEOUT,
		job_id="guard-compact-vectors",
		deduplicate=True,
	)


def run_compact_vectors() -> None:
	try:
		VectorStore.compact()
	except DiskLow as error:
		frappe.logger("guard").warning(str(error))
