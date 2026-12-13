"""Upkeep of the bare mirrors.

Daily: drop the refs of closed pull requests and repack. Weekly: drop the branches that Guard no
longer needs, then delete the objects that no ref reaches. Without the weekly step a mirror only
grows: the daily repack keeps every object, also those of closed pull requests and force pushes.
"""

from collections.abc import Callable

import frappe

from guard.git.store import PRUNE_TIMEOUT, GitStore
from guard.utils import db, disk

PULL_REFS = "refs/guard/pr/"
HEADS = "refs/heads/"
# Fetches before `store.NO_REFMAP` wrote these. Guard reads none of them.
REMOTES = "refs/remotes/"


def run() -> None:
	"""One repository at a time, so the repacks never compete for the cores."""
	_each(maintain, "maintenance")


def run_weekly() -> None:
	"""Queue a prune of each mirror, one job each: a prune of a large mirror takes most of an hour."""
	for (name,) in db.rows("SELECT name FROM `tabCode Repository`"):
		frappe.enqueue(
			"guard.git.maintenance.prune_repository",
			queue="long",
			timeout=PRUNE_TIMEOUT + 600,
			job_id=f"guard-prune-{name}",
			deduplicate=True,
			repository=str(name),
		)


def prune_repository(repository: str) -> None:
	store = GitStore(repository, db.value("Code Repository", repository, "clone_url") or "")
	if not (store.path / "HEAD").exists():
		return
	try:
		prune(store)
	except disk.DiskLow as error:
		frappe.logger("guard").warning(str(error))


def _each(action: Callable[[GitStore], None], label: str) -> None:
	for name, clone_url in db.rows("SELECT name, clone_url FROM `tabCode Repository`"):
		store = GitStore(str(name), clone_url or "")
		if not (store.path / "HEAD").exists():
			continue
		try:
			action(store)
		except Exception as error:
			frappe.log_error(str(error), f"Guard git {label}: {name}")


def maintain(store: GitStore) -> None:
	open_numbers = {
		str(number)
		for (number,) in db.rows(
			"SELECT number FROM `tabPull Request` WHERE repository = %s AND state = 'open'", (store.name,)
		)
	}
	store.delete_refs([ref for ref in store.refs(PULL_REFS) if ref[len(PULL_REFS) :] not in open_numbers])
	store.maintain()


def prune(store: GitStore) -> None:
	"""Prune writes a new pack before it deletes the old ones, so it needs free space of about the
	size of the mirror."""
	maintain(store)
	store.delete_refs([*stale_branches(store), *store.refs(REMOTES)])
	disk.ensure_space(f"The prune of the mirror of {store.name}", needed=store.size_kb() * 1024)
	store.prune()


def stale_branches(store: GitStore) -> list[str]:
	"""Branch refs that no index and no open pull request uses. A fetch with `--prune` prunes only
	the branches that its refspec names, so a branch that one review fetched stays forever."""
	keep = {
		str(branch).casefold()
		for (branch,) in db.rows(
			"""SELECT default_branch FROM `tabCode Repository` WHERE name = %(repository)s
			UNION SELECT branch FROM `tabRepository Index` WHERE repository = %(repository)s
			UNION SELECT base_branch FROM `tabPull Request` WHERE repository = %(repository)s AND state = 'open'""",
			{"repository": store.name},
		)
		if branch
	}
	return [ref for ref in store.refs(HEADS) if ref[len(HEADS) :].casefold() not in keep]
