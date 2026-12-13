"""Delete what Guard stores for repositories that do not need it, and rows that nothing points at.

The graph rows, the chunks, the vectors and the git mirror of a large repository take gigabytes.
Before this module, nothing deleted them: not when a repository was deleted, not when it lost access,
and not when nobody used it for a year. On 10 Dec the disk of the production site filled up.

- `purge_repository`: the indexes, the vectors and the mirror of one repository. The Code
  Repository row stays when it exists, so its reviews and findings stay too.
- `daily`: purge repositories without pull requests or pushes for `index_idle_days`, and run
  `sweep_orphans`: delete rows, vectors and folders whose repository, index or document is gone.
- `weekly`: `reclaim_tables` gives the space of deleted rows back to the disk.
"""

import shutil
import time
from contextlib import ExitStack
from pathlib import Path

import frappe
from frappe.utils import add_days, now_datetime

from guard import settings
from guard.git.store import GitStore
from guard.indexing.branches import delete_rows
from guard.indexing.indexer import DELETING, RUNNING, index_lock
from guard.indexing.vectors import TABLE as VECTOR_TABLE
from guard.utils import db, disk
from guard.utils.locks import file_lock

# Vectors deleted in one statement. The table has a large HNSW index: each delete updates it.
VECTOR_BATCH = 2000
# A sandbox runs for minutes. A folder older than this belongs to a worker that died.
SANDBOX_MAX_AGE = 24 * 3600
# A mirror younger than this can belong to a repository whose row is not committed yet.
MIRROR_MIN_AGE = 24 * 3600
# Each vector kind other than chunk points at a document. A vector whose document is gone is never read.
DOCUMENT_KINDS = {"finding": "Review Finding", "context": "Custom Context"}
GRAPH_TABLES = ("tabCode Chunk", "tabCode Entity", "tabCode Edge")
# A DELETE leaves the file of an InnoDB table as large as before: only a rebuild gives the space
# back to the operating system. These tables lose the most rows to purges and retention.
# Not Code Chunk: MariaDB rebuilds a table with a FULLTEXT index only with a lock (error 1846), and
# that lock stops every index run for the length of the rebuild.
RECLAIM_TABLES = ("tabWebhook Delivery", "tabCode Edge", "tabCode Entity")
RECLAIM_MIN_FREE = 1024**3  # bytes free inside a table before a rebuild is worth it
RECLAIM_MIN_SHARE = 0.25  # share of the table that is free inside it
SWEEP_TIMEOUT = 4 * 3600
PURGE_TIMEOUT = 2 * 3600


def daily() -> None:
	"""Queue the purges of idle repositories and the orphan sweep, each a job with its own timeout.
	A scheduled job gets the default timeout of its queue, which is too short for them."""
	if days := settings.index_idle_days():
		for repository in idle_repositories(days):
			enqueue_purge(repository)
	frappe.enqueue(
		"guard.indexing.purge.sweep_orphans",
		queue="long",
		timeout=SWEEP_TIMEOUT,
		job_id="guard-sweep-orphans",
		deduplicate=True,
	)


def weekly() -> None:
	frappe.enqueue(
		"guard.indexing.purge.reclaim_tables",
		queue="long",
		timeout=SWEEP_TIMEOUT,
		job_id="guard-reclaim-tables",
		deduplicate=True,
	)


def enqueue_purge(repository: str, forget: bool = False) -> None:
	frappe.enqueue(
		"guard.indexing.purge.purge_repository",
		queue="long",
		timeout=PURGE_TIMEOUT,
		job_id=f"guard-purge-{repository}",
		deduplicate=True,
		enqueue_after_commit=True,
		now=bool(frappe.flags.in_test),
		repository=repository,
		forget=forget,
	)


def purge_repository(repository: str, forget: bool = False) -> bool:
	"""Delete the indexes, the chunk vectors and the mirror of a repository.

	With `forget`, also delete its finding and context vectors: for a repository that is deleted.
	Return False, and change nothing, when a review of the repository is queued or running or a run
	holds the lock of one of its indexes. The next daily job, or the admin, tries again.
	"""
	if _in_review(repository):
		return False
	indexes = [
		str(name) for name in frappe.get_all("Repository Index", {"repository": repository}, pluck="name")
	]
	with ExitStack() as locks:
		for index in indexes:
			if not locks.enter_context(index_lock(index)):
				return False  # A run writes it now.
		if frappe.db.exists("Code Repository", repository):
			# Reviews and catch-up stop using the index before its rows go.
			db.set_values(
				"Code Repository",
				repository,
				{"default_index": None, "index_status": "Not Indexed", "size_kb": 0},
			)
			db.commit()
		for index in indexes:
			_release_locked(index)
		# Chunk vectors of the indexes went with their rows. These are the ones that a crash left.
		kinds = "" if forget else " AND `kind` = 'chunk'"
		_delete_vectors_where(
			f"SELECT name FROM `{VECTOR_TABLE}` WHERE `repository` = %s{kinds} LIMIT {VECTOR_BATCH}",
			(repository,),
		)
		if not remove_mirror(repository):
			return False
		if not frappe.db.exists("Code Repository", repository):
			# Deleted: nothing fetches into it again, so the lock file can go too.
			shutil.rmtree(GitStore(repository, "").path, ignore_errors=True)
	frappe.logger("guard").info(f"{repository}: purged the indexes and the mirror")
	return True


def release_index(index: str) -> bool:
	"""Delete the rows, the vectors and the document of one index. Return False when a run holds its
	lock. `branches.drop_index` has more guards: this is for indexes that nobody may use any more."""
	with index_lock(index) as acquired:
		if not acquired:
			return False
		_release_locked(index)
	return True


def _release_locked(index: str) -> None:
	"""The caller holds the lock of the index. First mark the index failed with no sha, as
	`branches.drop_index` does: a review that reads it now skips it, and does not read half the rows."""
	if frappe.db.exists("Repository Index", index):
		db.set_values(
			"Repository Index",
			index,
			{
				"status": "failed",
				"sha": None,
				"error": DELETING,
				"completed_at": now_datetime(),
			},
		)
		db.commit()
	delete_rows(index)
	if frappe.db.exists("Repository Index", index):
		frappe.delete_doc("Repository Index", index, ignore_permissions=True, force=True)
	db.commit()


def _in_review(repository: str) -> bool:
	return bool(
		db.scalar(
			"SELECT 1 FROM `tabCode Review` WHERE repository = %s AND status IN ('Queued', 'Running') LIMIT 1",
			(repository,),
		)
	)


def remove_mirror(repository: str) -> bool:
	"""Delete the bare mirror. Return False when a git command holds its lock.

	The lock file stays. A fetch that waits for the lock holds the file open: it gets the lock when
	this ends, finds no HEAD and makes the mirror again. A new lock file would let it write next to a
	command that holds the new one.
	"""
	path = GitStore(repository, "").path
	if not path.exists():
		return True
	lock = path / "guard.lock"
	with file_lock(lock) as acquired:
		if not acquired:
			return False
		for child in path.iterdir():
			if child == lock:
				continue
			if child.is_dir():
				shutil.rmtree(child, ignore_errors=True)
			else:
				child.unlink(missing_ok=True)
	return True


def idle_repositories(days: int) -> list[str]:
	"""Indexed repositories older than `days` whose default index, pull requests and reviews did
	not change in that time, and that no index run writes now. Each push to the default branch runs
	the index again, so `completed_at` is the time of the last push that Guard saw. Not so for a
	failed index: `catch_up` runs it again each day, so its `completed_at` is never old. A failed index
	has nothing that a review can use, so only the pull requests and reviews count."""
	since = add_days(now_datetime(), -days)
	rows = db.rows(
		"""SELECT r.name FROM `tabCode Repository` r
		LEFT JOIN `tabRepository Index` i ON i.name = r.default_index
		WHERE r.creation < %(since)s
			AND (IFNULL(r.default_index, '') != '' OR EXISTS
				(SELECT 1 FROM `tabRepository Index` x WHERE x.repository = r.name))
			AND IFNULL(IF(i.status = 'failed', NULL, i.completed_at), r.creation) < %(since)s
			AND NOT EXISTS (SELECT 1 FROM `tabRepository Index` x
				WHERE x.repository = r.name AND x.status IN %(running)s)
			AND NOT EXISTS (SELECT 1 FROM `tabPull Request` p WHERE p.repository = r.name AND p.modified >= %(since)s)
			AND NOT EXISTS (SELECT 1 FROM `tabCode Review` c WHERE c.repository = r.name AND c.creation >= %(since)s)""",
		{"since": since, "running": (*RUNNING, "submitted")},
	)
	return [str(name) for (name,) in rows]


def sweep_orphans() -> None:
	"""Daily: delete what a deleted repository, index or document left behind. Each step commits."""
	_remove_orphan_mirrors()
	repositories = set(frappe.get_all("Code Repository", pluck="name"))
	for index, repository in db.rows("SELECT name, repository FROM `tabRepository Index`"):
		if repository not in repositories:
			release_index(str(index))
	indexes = set(frappe.get_all("Repository Index", pluck="name"))
	for index in _graph_indexes() - indexes:
		delete_rows(index)
	_delete_orphan_vectors()
	_remove_old_sandboxes()


def reclaim_tables() -> None:
	"""Weekly: rebuild the tables that have much free space inside their file, so that the disk gets
	it back. Online (`LOCK=NONE`): reads and writes go on. A rebuild needs free disk of about the
	size of the table. A table that MariaDB cannot rebuild online is left, with a warning in the log."""
	for table in RECLAIM_TABLES:
		row = db.rows(
			"""SELECT data_length + index_length, data_free FROM information_schema.tables
			WHERE table_schema = DATABASE() AND table_name = %s""",
			(table,),
		)
		if not row:
			continue
		size, free = int(row[0][0] or 0), int(row[0][1] or 0)
		if free < RECLAIM_MIN_FREE or free < RECLAIM_MIN_SHARE * (size + free):
			continue
		try:
			disk.ensure_space(f"The rebuild of {table}", needed=size)
			# A constant table name.
			frappe.db.sql_ddl(
				f"ALTER TABLE `{table}` FORCE, ALGORITHM=INPLACE, LOCK=NONE"
			)  # nosemgrep: frappe-sql-format-injection
		except Exception as error:
			frappe.logger("guard").warning(f"Guard did not rebuild {table}: {error}")


def _remove_orphan_mirrors() -> None:
	"""Mirrors of repositories that are gone. Check each one just before the delete, and skip young
	ones: a repository made now can have a mirror before its row is committed."""
	cutoff = time.time() - MIRROR_MIN_AGE
	for path in _mirrors():
		name = path.name.removesuffix(".git")
		if path.stat().st_mtime > cutoff:
			continue
		db.commit()  # A new transaction, so that the check below sees rows committed since.
		if frappe.db.exists("Code Repository", name):
			continue
		if remove_mirror(name):
			shutil.rmtree(path, ignore_errors=True)


def _graph_indexes() -> set[str]:
	"""The indexes that graph rows point at. `index` leads a key of each table, so DISTINCT reads the
	key, not the rows."""
	found: set[str] = set()
	for table in GRAPH_TABLES:
		# A constant table name.
		rows = db.rows(f"SELECT DISTINCT `index` FROM `{table}`")  # nosemgrep: frappe-sql-format-injection
		found.update(str(index) for (index,) in rows if index)
	return found


def _delete_orphan_vectors() -> None:
	"""Chunk vectors of a chunk that is gone, and finding and context vectors of a document that is
	gone. `reembed_all`, `VectorStore.compact` and runs that died can leave them."""
	for kind, doctype in {"chunk": "Code Chunk", **DOCUMENT_KINDS}.items():
		# Constant table names. The kind is a parameter.
		_delete_vectors_where(
			f"""SELECT v.name FROM `{VECTOR_TABLE}` v LEFT JOIN `tab{doctype}` d ON d.name = v.ref
			WHERE v.kind = %s AND d.name IS NULL LIMIT {VECTOR_BATCH}""",  # nosemgrep: frappe-sql-format-injection
			(kind,),
		)


def _delete_vectors_where(select: str, values: tuple = ()) -> None:
	"""Delete the vectors that `select` names, in batches, with a commit after each one."""
	while names := tuple(str(name) for (name,) in db.rows(select, values)):
		db.execute(
			f"DELETE FROM `{VECTOR_TABLE}` WHERE name IN %s", (names,)
		)  # nosemgrep: frappe-sql-format-injection
		db.commit()


def _mirrors() -> list[Path]:
	root = Path(frappe.get_site_path("private", "guard", "git"))
	return [path for path in root.glob("*.git") if path.is_dir()] if root.exists() else []


def _remove_old_sandboxes() -> None:
	root = Path(frappe.get_site_path("private", "guard", "sandbox"))
	if not root.exists():
		return
	cutoff = time.time() - SANDBOX_MAX_AGE
	for path in root.iterdir():
		if path.is_dir() and path.stat().st_mtime < cutoff:
			shutil.rmtree(path, ignore_errors=True)
