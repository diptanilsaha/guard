"""Storage control: the disk guard, purges, mirror pruning, vector compaction and webhook retention."""

import os
import shutil
import time
from contextlib import contextmanager
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, add_to_date, now_datetime

from guard.api import health
from guard.git import maintenance
from guard.git.repository import store_for
from guard.git.store import GitStore
from guard.indexing import jobs, purge
from guard.indexing.indexer import DELETING, Indexer, IndexFailed
from guard.indexing.jobs import index_for
from guard.indexing.vectors import TABLE, VectorRow, VectorStore
from guard.tests.utils import TempRepo, make_repository
from guard.utils import cache, db, disk
from guard.webhooks import endpoint

GB = 1024**3
FILES = {"app/service.py": "def run():\n    return 1\n", "app/api.py": "from app.service import run\n"}


@contextmanager
def full_disk(free_gb: float = 1):
	"""Tests skip the disk check (`settings.min_free_disk_gb`). Turn it on, with this much free."""
	usage = disk.DiskUsage(total=100 * GB, free=int(free_gb * GB))
	with (
		patch.dict(frappe.flags, {"guard_check_disk": True}),
		patch.object(disk, "usage", return_value=usage),
	):
		yield


def rows_of(index: str) -> int:
	return sum(
		int(
			db.scalar(f"SELECT COUNT(*) FROM `{table}` WHERE `index` = %s", (index,)) or 0
		)  # nosemgrep: frappe-sql-format-injection
		for table in purge.GRAPH_TABLES
	)


def vectors_of(repository: str) -> int:
	return int(
		db.scalar(f"SELECT COUNT(*) FROM `{TABLE}` WHERE repository = %s", (repository,)) or 0
	)  # nosemgrep: frappe-sql-format-injection


class IndexedCase(IntegrationTestCase):
	def setUp(self):
		self.repo = TempRepo(FILES)
		self.addCleanup(self.repo.cleanup)
		self.repository = make_repository(self.repo, full_name=f"acme/{frappe.generate_hash(length=6)}")
		self.index = index_for(self.repository)
		Indexer(self.index).run()
		frappe.db.set_value("Code Repository", self.repository, "default_index", self.index)


class TestDiskGuard(IntegrationTestCase):
	def test_an_index_does_not_start_on_a_full_disk(self):
		repo = TempRepo(FILES)
		self.addCleanup(repo.cleanup)
		repository = make_repository(repo, full_name=f"acme/{frappe.generate_hash(length=6)}")
		with full_disk():
			index = jobs.enqueue_index(repository)
		self.assertEqual(db.value("Code Repository", repository, "index_status"), "Failed")
		# Failed, not left `submitted`: `catch_up` runs it again after an hour.
		self.assertEqual(db.value("Repository Index", index, "status"), "failed")
		self.assertEqual(rows_of(index), 0)
		# Nothing was fetched: the mirror was not even made.
		self.assertFalse((GitStore(repository, "").path / "HEAD").exists())

	def test_a_completed_index_stays_usable_on_a_full_disk(self):
		repo = TempRepo(FILES)
		self.addCleanup(repo.cleanup)
		repository = make_repository(repo, full_name=f"acme/{frappe.generate_hash(length=6)}")
		index = jobs.ensure_fresh(repository)
		head = repo.commit({"b.py": "y = 2\n"}, "push")
		with full_disk(), self.assertRaises(IndexFailed):
			jobs.ensure_fresh(repository, sha=head)
		self.assertEqual(db.value("Repository Index", index, "status"), "completed")

	def test_a_queued_run_on_a_full_disk_keeps_a_completed_index(self):
		repo = TempRepo(FILES)
		self.addCleanup(repo.cleanup)
		repository = make_repository(repo, full_name=f"acme/{frappe.generate_hash(length=6)}")
		index = jobs.ensure_fresh(repository)
		repo.commit({"b.py": "y = 2\n"}, "push")
		with full_disk():
			jobs.enqueue_index(repository)
		self.assertEqual(db.value("Repository Index", index, "status"), "completed")
		self.assertEqual(db.value("Code Repository", repository, "index_status"), "Indexed")
		self.assertTrue(rows_of(index))

	def test_zero_turns_the_check_off(self):
		with full_disk(0), patch("guard.settings.min_free_disk_gb", return_value=0):
			self.assertFalse(disk.low())
			disk.ensure_space("work")

	def test_needed_bytes_count(self):
		with patch("guard.settings.min_free_disk_gb", return_value=10), full_disk(15):
			self.assertFalse(disk.low())
			self.assertTrue(disk.low(needed=10 * GB))


class TestPurge(IndexedCase):
	def test_purge_deletes_indexes_vectors_and_mirror_and_keeps_the_repository(self):
		self.assertTrue(rows_of(self.index))
		self.assertTrue(vectors_of(self.repository))
		VectorStore().upsert([VectorRow("f-keep", "finding", "f-keep", self.repository, [0.1] * 8)])
		mirror = GitStore(self.repository, "").path
		self.assertTrue(mirror.exists())

		self.assertTrue(purge.purge_repository(self.repository))

		self.assertEqual(rows_of(self.index), 0)
		self.assertFalse(frappe.db.exists("Repository Index", self.index))
		self.assertFalse((mirror / "HEAD").exists())
		row = db.values("Code Repository", self.repository, ("default_index", "index_status")) or {}
		self.assertEqual((row["default_index"], row["index_status"]), (None, "Not Indexed"))
		# The finding vectors stay: the repository and its findings stay.
		self.assertEqual(vectors_of(self.repository), 1)

	def test_the_next_index_rebuilds_after_a_purge(self):
		purge.purge_repository(self.repository)
		index = jobs.ensure_fresh(self.repository)
		self.assertEqual(db.value("Repository Index", index, "status"), "completed")
		self.assertTrue(rows_of(index))

	def test_deleting_the_repository_deletes_everything(self):
		VectorStore().upsert([VectorRow("f-gone", "finding", "f-gone", self.repository, [0.1] * 8)])
		frappe.delete_doc("Code Repository", self.repository, force=True, ignore_permissions=True)
		self.assertEqual(rows_of(self.index), 0)
		self.assertEqual(vectors_of(self.repository), 0)
		# In tests the job runs inside `on_trash`, before the row goes, so the lock file stays. After a
		# real delete the job runs after the commit and deletes the folder too.
		self.assertFalse((GitStore(self.repository, "").path / "HEAD").exists())

	def test_deleting_an_index_in_desk_deletes_its_rows(self):
		frappe.db.set_value("Code Repository", self.repository, "default_index", None)
		frappe.delete_doc("Repository Index", self.index, force=True, ignore_permissions=True)
		self.assertEqual(rows_of(self.index), 0)

	def test_a_locked_index_stops_the_purge_before_any_change(self):
		with patch("guard.indexing.purge.index_lock") as lock:
			lock.return_value.__enter__.return_value = False
			self.assertFalse(purge.purge_repository(self.repository))
		self.assert_untouched()

	def test_a_running_review_stops_the_purge(self):
		with patch("guard.indexing.purge._in_review", return_value=True):
			self.assertFalse(purge.purge_repository(self.repository))
		self.assert_untouched()

	def assert_untouched(self):
		self.assertEqual(db.value("Repository Index", self.index, "status"), "completed")
		self.assertEqual(db.value("Code Repository", self.repository, "default_index"), self.index)
		self.assertTrue((GitStore(self.repository, "").path / "HEAD").exists())

	def test_a_waiting_fetch_rebuilds_the_mirror(self):
		# The lock file stays, so a fetch that waited for it makes the mirror again.
		purge.remove_mirror(self.repository)
		self.assertTrue((GitStore(self.repository, "").path / "guard.lock").exists())
		store_for(self.repository).fetch_branches("main")
		self.assertTrue(store_for(self.repository).has_commit(self.repo.head()))


class TestIdle(IndexedCase):
	def age(self, days: int) -> None:
		old = add_days(now_datetime(), -days)
		db.execute("UPDATE `tabCode Repository` SET creation = %s WHERE name = %s", (old, self.repository))
		db.execute("UPDATE `tabRepository Index` SET completed_at = %s WHERE name = %s", (old, self.index))

	def daily(self, days: int):
		with (
			patch("guard.settings.index_idle_days", return_value=days),
			patch("guard.indexing.purge.enqueue_purge") as enqueue,
			patch("guard.indexing.purge.frappe.enqueue"),
		):
			purge.daily()
		return [c.args[0] for c in enqueue.call_args_list]

	def test_an_idle_repository_is_released(self):
		self.age(100)
		self.assertIn(self.repository, self.daily(90))

	def test_a_running_index_keeps_it(self):
		self.age(100)
		frappe.db.set_value("Repository Index", self.index, "status", "processing")
		self.assertNotIn(self.repository, purge.idle_repositories(90))

	def test_a_recent_push_keeps_it(self):
		self.age(100)
		frappe.db.set_value("Repository Index", self.index, "completed_at", now_datetime())
		self.assertNotIn(self.repository, purge.idle_repositories(90))

	def test_a_failed_index_does_not_keep_it(self):
		# Catch-up runs a failed index again each day, so its end time is always recent.
		self.age(100)
		db.set_values(
			"Repository Index", self.index, {"status": "failed", "error": "x", "completed_at": now_datetime()}
		)
		self.assertIn(self.repository, purge.idle_repositories(90))

	def test_a_recent_pull_request_keeps_it(self):
		self.age(100)
		frappe.get_doc(
			{
				"doctype": "Pull Request",
				"repository": self.repository,
				"number": 1,
				"title": "t",
				"state": "open",
			}
		).insert(ignore_permissions=True)
		self.assertNotIn(self.repository, purge.idle_repositories(90))

	def test_zero_days_releases_nothing(self):
		self.age(1000)
		self.assertEqual(self.daily(0), [])


class TestSweep(IndexedCase):
	def test_orphans_are_deleted(self):
		store = VectorStore()
		store.upsert(
			[
				VectorRow("orphan-finding", "finding", "no-such-finding", self.repository, [0.1] * 8),
				VectorRow("orphan-chunk", "chunk", "no-such-chunk", self.repository, [0.1] * 8),
			]
		)
		db.execute(
			"UPDATE `tabCode Chunk` SET `index` = 'no-such-index' WHERE name = %s",
			(db.value("Code Chunk", {"index": self.index}, "name"),),
		)
		stray = self.mirror("no-such-repository", age=2 * 24 * 3600)
		young = self.mirror("not-committed-yet", age=0)
		kept = vectors_of(self.repository) - 2

		purge.sweep_orphans()

		self.assertFalse(
			db.scalar(f"SELECT 1 FROM `{TABLE}` WHERE name LIKE 'orphan-%%'")
		)  # nosemgrep: frappe-sql-format-injection
		self.assertFalse(db.scalar("SELECT 1 FROM `tabCode Chunk` WHERE `index` = 'no-such-index'"))
		self.assertFalse(stray.exists())
		self.assertTrue(young.exists())
		# The moved chunk lost its vector with it. The rest of the index stays.
		self.assertEqual(vectors_of(self.repository), kept - 1)
		self.assertTrue(rows_of(self.index))
		self.assertTrue(GitStore(self.repository, "").path.exists())

	def mirror(self, name: str, age: int):
		path = GitStore(name, "").path
		(path / "objects").mkdir(parents=True, exist_ok=True)
		self.addCleanup(shutil.rmtree, path, ignore_errors=True)
		then = time.time() - age
		os.utime(path, (then, then))
		return path


class TestMirrorPrune(IndexedCase):
	def test_stale_branches_and_their_objects_go(self):
		self.repo.branch_off("old-feature")
		sha = self.repo.commit({"tmp.py": "z = 3\n"}, "only on a branch")
		self.repo.git("checkout", "-q", "main")
		store = store_for(self.repository)
		store.fetch_branches("old-feature")
		self.assertTrue(store.has_commit(sha))
		# A fetch writes no remote-tracking refs. Older mirrors have them: the prune deletes them.
		self.assertEqual(store.refs("refs/remotes/"), [])
		store._git("update-ref", "refs/remotes/origin/old-feature", sha)

		self.assertEqual(maintenance.stale_branches(store), ["refs/heads/old-feature"])
		with patch("guard.git.store.PRUNE_GRACE", "now"):
			maintenance.prune(store)

		self.assertEqual(store.refs("refs/heads/"), ["refs/heads/main"])
		self.assertFalse(store.has_commit(sha))
		self.assertTrue(store.has_commit(self.repo.head()))

	def test_branches_of_open_pull_requests_and_indexes_stay(self):
		for branch in ("release", "hotfix"):
			self.repo.git("branch", branch)
		store = store_for(self.repository)
		store.fetch_branches("release", "hotfix")
		frappe.get_doc(
			{
				"doctype": "Pull Request",
				"repository": self.repository,
				"number": 2,
				"title": "t",
				"state": "open",
				"base_branch": "release",
			}
		).insert(ignore_permissions=True)
		index_for(self.repository, "hotfix")
		self.assertEqual(maintenance.stale_branches(store), [])


class TestVectorCompaction(IntegrationTestCase):
	def setUp(self):
		if not VectorStore.native():
			self.skipTest("needs native MariaDB vectors")

	def tearDown(self):
		# The rebuild runs DDL, which commits. Delete the rows of this test by hand.
		db.execute(
			f"DELETE FROM `{TABLE}` WHERE name LIKE 'compact-%%'"
		)  # nosemgrep: frappe-sql-format-injection
		frappe.db.commit()  # nosemgrep: frappe-manual-commit

	def test_a_rebuild_keeps_every_row(self):
		dimensions = VectorStore.dimensions()
		rows = [
			VectorRow(f"compact-{i}", "chunk", f"compact-{i}", "r", [float(i + 1)] * dimensions)
			for i in range(30)
		]
		VectorStore().upsert(rows)
		before = int(
			db.scalar(f"SELECT COUNT(*) FROM `{TABLE}`") or 0
		)  # nosemgrep: frappe-sql-format-injection

		self.assertTrue(VectorStore.compact(force=True))

		self.assertEqual(
			int(db.scalar(f"SELECT COUNT(*) FROM `{TABLE}`") or 0), before
		)  # nosemgrep: frappe-sql-format-injection
		self.assertEqual(
			VectorStore().nearest("chunk", [1.0] * dimensions, k=1, repositories=["r"])[0][1], 0.0
		)
		self.assertFalse(db.rows("SHOW TABLES LIKE %s", (f"{TABLE}_old",)))

	def test_a_rebuild_that_died_after_the_swap_loses_nothing(self):
		dimensions = VectorStore.dimensions()
		VectorStore().upsert([VectorRow("compact-late", "chunk", "compact-late", "r", [1.0] * dimensions)])
		old = f"{TABLE}_old"
		frappe.db.sql_ddl(f"CREATE TABLE `{old}` LIKE `{TABLE}`")
		db.execute(
			f"INSERT INTO `{old}` SELECT * FROM `{TABLE}` WHERE name = 'compact-late'"
		)  # nosemgrep: frappe-sql-format-injection
		db.execute(
			f"DELETE FROM `{TABLE}` WHERE name = 'compact-late'"
		)  # nosemgrep: frappe-sql-format-injection

		VectorStore.compact(force=True)

		self.assertTrue(
			db.scalar(f"SELECT 1 FROM `{TABLE}` WHERE name = 'compact-late'")
		)  # nosemgrep: frappe-sql-format-injection
		self.assertFalse(db.rows("SHOW TABLES LIKE %s", (old,)))

	def test_a_healthy_table_is_left_alone(self):
		with (
			patch.object(VectorStore, "sizes", return_value=(100, 150)),
			patch("guard.indexing.vectors._rebuild") as rebuild,
		):
			self.assertFalse(VectorStore.compact())
		rebuild.assert_not_called()

	def test_a_full_disk_stops_the_rebuild(self):
		with patch.object(VectorStore, "sizes", return_value=(GB, 5 * GB)), full_disk(1):
			with self.assertRaises(disk.DiskLow):
				VectorStore.compact()


class TestDeliveryRetention(IntegrationTestCase):
	def delivery(self, status: str, days: int) -> str:
		doc = frappe.get_doc(
			{
				"doctype": "Webhook Delivery",
				"delivery_id": frappe.generate_hash(),
				"event": "push",
				"status": status,
				"payload": '{"a": 1}',
			}
		).insert(ignore_permissions=True)
		db.execute(
			"UPDATE `tabWebhook Delivery` SET creation = %s WHERE name = %s",
			(add_days(now_datetime(), -days), doc.name),
		)
		return str(doc.name)

	def test_payloads_of_handled_deliveries_are_cleared_and_old_rows_deleted(self):
		handled = self.delivery("Processed", 2)
		failed = self.delivery("Failed", 2)
		fresh = self.delivery("Ignored", 0)
		old = self.delivery("Failed", 31)

		endpoint.cleanup_deliveries()

		self.assertFalse(db.value("Webhook Delivery", handled, "payload"))
		self.assertTrue(db.value("Webhook Delivery", failed, "payload"))
		self.assertTrue(db.value("Webhook Delivery", fresh, "payload"))
		self.assertFalse(frappe.db.exists("Webhook Delivery", old))


class TestHealth(IntegrationTestCase):
	def intake(self, recent: dict, before: dict) -> bool:
		with patch.object(health, "_deliveries", side_effect=[recent, before]):
			return health.intake()["stalled"]

	def test_pull_request_events_that_stop_while_pushes_go_on_alert(self):
		self.assertTrue(self.intake({"push": 40}, {"push": 100, "pull_request": 20}))
		with (
			patch.object(health, "_deliveries", side_effect=[{"push": 40}, {"pull_request": 2}]),
			patch("guard.api.health.notify.admins") as admins,
			patch.object(health.disk, "low", return_value=False),
		):
			health.check_storage()
		self.assertIn("webhook events stopped", admins.call_args.args[0])

	def test_a_quiet_night_with_only_pushes_does_not_alert(self):
		self.assertFalse(self.intake({"push": 40}, {"push": 100}))

	def test_all_deliveries_that_stop_alert(self):
		self.assertTrue(self.intake({}, {"push": 100}))
		self.assertFalse(self.intake({}, {}))

	def test_a_full_disk_alerts(self):
		with (
			full_disk(1),
			patch("guard.api.health.notify.admins") as admins,
			patch.object(health, "intake", return_value={"stalled": False}),
		):
			health.check_storage()
		self.assertIn("GB of disk is free", admins.call_args.args[0])

	def test_status_reports_storage(self):
		frappe.set_user("Administrator")
		storage = health.status()["storage"]
		self.assertIn("free_gb", storage)
		self.assertTrue(storage["tables"])


class TestReclaim(IntegrationTestCase):
	def reclaim(self, size: int, free: int) -> list[str]:
		with (
			patch("guard.indexing.purge.db.rows", return_value=[(size, free)]),
			patch.object(frappe.db, "sql_ddl") as ddl,
		):
			purge.reclaim_tables()
		return [c.args[0] for c in ddl.call_args_list]

	def test_a_table_with_much_free_space_is_rebuilt_online(self):
		statements = self.reclaim(4 * GB, 3 * GB)
		self.assertEqual(len(statements), len(purge.RECLAIM_TABLES))
		self.assertIn("FORCE, ALGORITHM=INPLACE, LOCK=NONE", statements[0])

	def test_each_table_can_be_rebuilt_online(self):
		# A FULLTEXT index makes MariaDB refuse `LOCK=NONE`, so the weekly job would only log a warning.
		fulltext = db.rows(
			"""SELECT DISTINCT table_name FROM information_schema.statistics
			WHERE table_schema = DATABASE() AND index_type = 'FULLTEXT' AND table_name IN %s""",
			(purge.RECLAIM_TABLES,),
		)
		self.assertFalse(fulltext, "a table in RECLAIM_TABLES has a FULLTEXT index")

	def test_a_table_with_little_free_space_is_left(self):
		self.assertEqual(self.reclaim(40 * GB, 2 * GB), [])
		self.assertEqual(self.reclaim(GB, GB // 2), [])


class TestCatchUpFailed(IndexedCase):
	def setUp(self):
		super().setUp()
		self.addCleanup(cache.delete, jobs.RETRY_KEY.format(self.index))

	def mark_failed(self, minutes_ago: int, index: str = "", error: str = "[Errno 28] No space left"):
		db.set_values(
			"Repository Index",
			index or self.index,
			{
				"status": "failed",
				"error": error,
				"completed_at": add_to_date(now_datetime(), minutes=-minutes_ago),
			},
		)

	def catch_up(self) -> list[str]:
		"""The repositories that catch-up queues."""
		with patch("guard.indexing.branches.catch_up"), patch("guard.indexing.jobs.enqueue_index") as enqueue:
			jobs.catch_up()
		return [c.args[0] for c in enqueue.call_args_list]

	def test_a_failed_index_runs_again_after_an_hour(self):
		self.mark_failed(minutes_ago=90)
		with patch("guard.indexing.branches.catch_up"):
			jobs.catch_up()
		self.assertEqual(db.value("Repository Index", self.index, "status"), "completed")
		self.assertFalse(db.value("Repository Index", self.index, "error"))

	def test_a_recent_failure_waits(self):
		self.mark_failed(minutes_ago=10)
		self.assertEqual(self.catch_up(), [])

	def test_each_retry_waits_twice_as_long(self):
		self.mark_failed(minutes_ago=90)
		self.assertEqual(self.catch_up(), [self.repository])
		self.assertEqual(self.catch_up(), [], "the next retry waits 2 hours")
		self.mark_failed(minutes_ago=150)
		self.assertEqual(self.catch_up(), [self.repository])
		self.mark_failed(minutes_ago=24 * 60)
		cache.set(jobs.RETRY_KEY.format(self.index), 20, ttl=60)
		self.assertEqual(self.catch_up(), [self.repository], "at most a day")

	def test_a_first_index_that_failed_runs_again(self):
		repo = TempRepo(FILES)
		self.addCleanup(repo.cleanup)
		repository = make_repository(repo, full_name=f"acme/{frappe.generate_hash(length=6)}")
		index = index_for(repository)
		self.addCleanup(cache.delete, jobs.RETRY_KEY.format(index))
		self.mark_failed(minutes_ago=90, index=index)
		self.assertFalse(db.value("Code Repository", repository, "default_index"))
		self.assertIn(repository, self.catch_up())

	def test_an_index_that_a_purge_deletes_does_not_run(self):
		self.mark_failed(minutes_ago=90, error=DELETING)
		self.assertEqual(self.catch_up(), [])

	def test_a_full_disk_runs_no_failed_index(self):
		self.mark_failed(minutes_ago=90)
		with full_disk(), patch("guard.indexing.jobs.store_for", wraps=store_for) as store:
			self.assertNotIn(self.repository, self.catch_up())
		# Not fetched: on a full disk a fetch makes it worse. Completed indexes go on as before.
		self.assertNotIn(self.repository, [c.args[0] for c in store.call_args_list])

	def test_a_failed_fetch_of_a_failed_index_adds_no_error_log(self):
		self.mark_failed(minutes_ago=90)
		# Not a GitError: a lost token raises a provider error, and the other repositories go on.
		with (
			patch.object(GitStore, "fetch_branches", side_effect=RuntimeError("no token")),
			patch.object(frappe, "log_error") as log_error,
		):
			self.assertEqual(self.catch_up(), [])
		log_error.assert_not_called()
		self.assertEqual(db.value("Repository Index", self.index, "status"), "failed")
