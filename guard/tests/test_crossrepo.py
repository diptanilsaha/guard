from contextlib import ExitStack
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase, UnitTestCase

from guard.git.diff import parse_diff
from guard.indexing import languages
from guard.indexing.jobs import ensure_fresh
from guard.llm.client import use_responder
from guard.providers.base import PullRequestInfo
from guard.review import crossrepo, pull_requests, trigger
from guard.tests.fakes import FakeAdapter, scripted
from guard.tests.utils import TempRepo, make_repository

PILOT_API = """import frappe


@frappe.whitelist()
def heartbeat():
    return "ok"


@frappe.whitelist()
def status():
    return "up"
"""

ROUTER = """from atlas.base import Router

api = Router(prefix="api")
"""

ROUTES = """from atlas.router import api

vms = api.subrouter(
    "virtual-machines",
)


@vms.post("<vm_id>/actions/stop")
def stop(vm_id):
    return vm_id


@vms.get("<vm_id>")
def get(vm_id):
    return vm_id
"""

CLIENT = """from central.api.pilot import status


class Client:
    def heartbeat(self):
        return self.forward("central.api.pilot.heartbeat", "GET")

    def stop(self, name):
        return self._request(
            "POST", f"virtual-machines/{quote(name, safe='')}/actions/stop"
        )

    def ping(self):
        return status()
"""

PATCHED = (
	"guard.review.pipeline",
	"guard.review.trigger",
	"guard.learning.approve",
	"guard.conversation.threads",
	"guard.learning.addressed",
)


class TestCrossRepository(IntegrationTestCase):
	"""A provider repository (central + atlas code) and a consumer (pilot) in one team."""

	def setUp(self):
		suffix = frappe.generate_hash(length=6)
		self.provider_repo = TempRepo(
			{
				"central/__init__.py": "",
				"central/api/__init__.py": "",
				"central/api/pilot.py": PILOT_API,
				"atlas/__init__.py": "",
				"atlas/router.py": ROUTER,
				"atlas/routes.py": ROUTES,
			}
		)
		self.consumer_repo = TempRepo({"pilot/__init__.py": "", "pilot/client.py": CLIENT})
		self.provider = make_repository(self.provider_repo, full_name=f"acme/central-{suffix}")
		self.consumer = make_repository(self.consumer_repo, full_name=f"acme/pilot-{suffix}")
		team = frappe.get_doc(
			{
				"doctype": "Guard Team",
				"team_name": f"acme-{suffix}",
				"code_provider": "Test Provider",
				"namespace": f"acme-{suffix}",
			}
		).insert(ignore_permissions=True)
		for repository in (self.provider, self.consumer):
			frappe.db.set_value("Code Repository", repository, "team", team.name)
			ensure_fresh(repository)
		self.stack = ExitStack()

	def tearDown(self):
		self.stack.close()
		self.provider_repo.cleanup()
		self.consumer_repo.cleanup()

	def open_pull_request(self, repo: TempRepo, repository: str, files: dict, number: int) -> FakeAdapter:
		base = repo.head()
		repo.branch_off("feature")
		head = repo.commit(files, "change")
		info = PullRequestInfo(
			number, "Change", "", "ada", "open", False, "main", "feature", base, head, "https://x"
		)
		adapter = FakeAdapter(info)
		for module in PATCHED:
			self.stack.enter_context(patch(f"{module}.adapter_for_repository", return_value=adapter))
		pr = str(pull_requests.upsert(repository, info).name)
		with use_responder(scripted([[("submit_review", {"summary": "s", "confidence_score": 4})]])):
			trigger.consider(pr, "open")
		return adapter

	def test_deleting_what_another_repository_uses(self):
		api = PILOT_API.replace('@frappe.whitelist()\ndef heartbeat():\n    return "ok"\n\n\n', "")
		routes = ROUTES.replace(
			'@vms.post("<vm_id>/actions/stop")\ndef stop(vm_id):\n    return vm_id\n\n\n', ""
		)
		adapter = self.open_pull_request(
			self.provider_repo, self.provider, {"central/api/pilot.py": api, "atlas/routes.py": routes}, 1
		)
		summary = adapter.named("post_comment")[0]
		consumer = frappe.db.get_value("Code Repository", self.consumer, "full_name")
		self.assertIn(f"2 uses in `{consumer}` may break.", summary)
		self.assertIn("<summary><b>Impact</b></summary>", summary)
		self.assertIn("-.->|breaks|", summary)
		titles = [comment.body for comment in adapter.named("create_review")[0]]
		self.assertTrue(any("Removing `heartbeat` breaks 1 use" in t for t in titles), titles)

	def test_calling_what_does_not_exist(self):
		client = CLIENT.replace("central.api.pilot.heartbeat", "central.api.pilot.nope").replace(
			"actions/stop", "actions/hibernate"
		)
		adapter = self.open_pull_request(self.consumer_repo, self.consumer, {"pilot/client.py": client}, 2)
		titles = [comment.body for comment in adapter.named("create_review")[0]]
		self.assertTrue(any("`central.api.pilot.nope` does not exist" in t for t in titles), titles)
		self.assertTrue(any("matches POST virtual-machines/*/actions/hibernate" in t for t in titles), titles)

	def test_a_method_merged_after_the_index_exists(self):
		# pilot#690: central merged the method 20 minutes before the review, and its index was older.
		self.provider_repo.commit(
			{"central/api/pilot.py": PILOT_API + '\n\n@frappe.whitelist()\ndef fresh():\n    return "new"\n'},
			"add fresh",
		)
		client = CLIENT.replace("central.api.pilot.heartbeat", "central.api.pilot.fresh")
		adapter = self.open_pull_request(self.consumer_repo, self.consumer, {"pilot/client.py": client}, 3)
		self.assertFalse(self.bodies(adapter, "does not exist"))

	def test_names_that_a_module_imports_exist(self):
		# guard#13: `frappe/query_builder/__init__.py` has `from pypika import *`, so
		# `frappe.query_builder.Case` exists, but the index has no entity for it.
		head = self.provider_repo.commit(
			{
				"central/query/__init__.py": "from pypika import *\nfrom central.api.pilot import status as up\n",
				# A cycle of star imports ends.
				"central/utils/__init__.py": "from .data import *\nfrom central.utils.more import *\n",
				"central/utils/more.py": "from central.utils import *  # noqa: F403\n",
				"central/utils/data.py": "def cint(value):\n    return int(value)\n",
			},
			"add modules that re-export",
		)
		ensure_fresh(self.provider, sha=head)
		client = (
			"from central.query import Case, up  # noqa\nfrom central.utils import cint\n"
			"from central.utils import nothing\n"
		)
		adapter = self.open_pull_request(self.consumer_repo, self.consumer, {"pilot/query.py": client}, 6)
		# The star import of central.utils comes from central, which has no `nothing`.
		found = [c.body for c in adapter.named("create_review")[0] if "does not exist" in c.body]
		self.assertEqual(len(found), 1, found)
		self.assertIn("`central.utils.nothing` does not exist", found[0])

	def test_strings_that_only_look_like_methods(self):
		# suite#881: a contract names `admin.invites.get`, and the other repository has an `admin`
		# package but no `admin.invites`. A JSON file holds no calls either.
		files = {
			"pilot/contract.ts": 'export const op = "central.invites.get"\n',
			"pilot/contract.json": '{"op": "central.api.pilot.nope"}\n',
		}
		adapter = self.open_pull_request(self.consumer_repo, self.consumer, files, 4)
		self.assertFalse(self.bodies(adapter, "does not exist"))

	def test_a_route_definition_is_not_a_call(self):
		# pilot#557: its own new route `/<name>/actions/clone` was read as a call to atlas.
		server = '@app.post("/api/virtual-machines/<vm_id>/actions/hibernate")\ndef hibernate(vm_id):\n    return vm_id\n'
		adapter = self.open_pull_request(self.consumer_repo, self.consumer, {"pilot/server.py": server}, 5)
		self.assertFalse(self.bodies(adapter, "No route in"))

	def test_own_route_tables_and_tests_are_not_calls(self):
		# suite#881: about 25 P1s. Its own `Route("PUT", "uploads/{id}/chunk", ...)` table, calls to
		# the routes that the pull request adds, and tests that ask for a wrong path on purpose
		# were all checked against the routes of other repositories.
		table = 'ROUTES = (\n    Route(\n        "POST",\n        "virtual-machines/{vm}/actions/hibernate",\n        "hibernate",\n    ),\n)\n'
		caller = (
			'def hibernate(name):\n    return api("POST", f"virtual-machines/{name}/actions/hibernate")\n'
		)
		test = 'def test_unknown():\n    call("POST", "virtual-machines/vm-1/actions/nope")\n'
		files = {"pilot/table.py": table, "pilot/drive.py": caller, "pilot/tests/test_drive.py": test}
		adapter = self.open_pull_request(self.consumer_repo, self.consumer, files, 6)
		self.assertFalse(self.bodies(adapter, "No route in"))

	def test_a_frappe_method_url_is_not_a_route_call(self):
		# suite#881: `/api/v2/method/login` was checked against a `login` route of pilot.
		from guard.indexing import routes
		from guard.review import crossrepo

		other = crossrepo.OtherRepository("acme/pilot", "r", "i")
		other.__dict__.update(routes=[("POST", "auth/login/otp", "pilot/auth.py", 1)], newer_head=None)
		for text, expected in (("/api/v2/method/login/otp", 0), ("/api/v2/auth/login/start", 1)):
			[call] = routes.client_calls([f'requests.post("{text}")'], set())
			self.assertEqual(len(crossrepo._missing_route("a.py", call, [other], [])), expected, text)

	def test_own_packages_without_an_index(self):
		# guard#35: erpnext and erpnext-14 both have the `erpnext` package. While the index of erpnext
		# was not ready, a name in a new module of erpnext was checked against erpnext-14.
		root = self.provider_repo.path
		fork_repo = TempRepo({str(f.relative_to(root)): f.read_text() for f in root.rglob("*.py")})
		self.addCleanup(fork_repo.cleanup)
		fork = make_repository(fork_repo, full_name=f"acme/central-14-{frappe.generate_hash(length=4)}")
		team = frappe.db.get_value("Code Repository", self.provider, "team")
		frappe.db.set_value("Code Repository", fork, "team", team)
		ensure_fresh(fork)
		files = parse_diff(
			"diff --git a/central/api/defaults.py b/central/api/defaults.py\nnew file mode 100644\n"
			"--- /dev/null\n+++ b/central/api/defaults.py\n@@ -0,0 +1,2 @@\n"
			'+STOCK = "Stock Adjustment"\n+from central.api.defaults import STOCK  # noqa\n'
		)
		head = {
			"central/api/defaults.py": 'STOCK = "Stock Adjustment"\nfrom central.api.defaults import STOCK\n'
		}
		others = crossrepo.linked(self.provider, "Test Provider", [])
		self.assertIn(fork, [o.repository for o in others])

		def read(path: str) -> str | None:
			target = root / path
			return head.get(path) or (target.read_text() if target.is_file() else None)

		for own_index in (None, str(frappe.db.get_value("Code Repository", self.provider, "default_index"))):
			found = crossrepo.missing_targets(files, read, others, own_index)
			self.assertFalse([f.title for f in found if "does not exist" in f.title], own_index)
		# Only a script outside the package changes: the head has `central/__init__.py`.
		script = parse_diff(
			"diff --git a/scripts/seed.py b/scripts/seed.py\nnew file mode 100644\n"
			"--- /dev/null\n+++ b/scripts/seed.py\n@@ -0,0 +1 @@\n+from central.api.defaults import STOCK\n"
		)
		head["scripts/seed.py"] = "from central.api.defaults import STOCK\n"
		self.assertFalse(crossrepo.missing_targets(script, read, others, None))
		# A repository without the package still gets the finding.
		self.assertTrue(crossrepo.missing_targets(script, head.get, others, None))

	def bodies(self, adapter: FakeAdapter, text: str) -> list[str]:
		posted = [c.body for review in adapter.named("create_review") for c in review]
		return [body for body in posted + adapter.named("post_comment") if text in body]


class TestReexports(UnitTestCase):
	def test_a_star_import_is_recorded(self):
		(ref,) = languages.imports("python", "from pypika import *\n")
		self.assertTrue(ref.star)
		self.assertEqual(ref.names, {})

	def test_the_sources_of_a_name(self):
		text = "from pypika import *\nfrom .data import *\nfrom x import y as Case\n"
		sources = crossrepo._reexport_sources(text, "frappe.utils", "frappe/utils/__init__.py", "Case")
		self.assertEqual(sources, [None, "pypika", "frappe.utils.data"])
		self.assertEqual(crossrepo._reexport_sources(text, "a", "a.py", "Other"), ["pypika", "data"])

	def test_relative_imports_are_absolute(self):
		self.assertEqual(crossrepo._absolute(".data", "app.utils", True), "app.utils.data")
		self.assertEqual(crossrepo._absolute(".data", "app.utils.x", False), "app.utils.data")
		self.assertEqual(crossrepo._absolute("..data", "app.utils.x", False), "app.data")
		self.assertEqual(crossrepo._absolute(".", "app.utils.x", False), "app.utils")
		self.assertEqual(crossrepo._absolute("pypika", "frappe.utils", True), "pypika")
		# Invalid Python: more dots than packages. Do not wrap around.
		self.assertEqual(crossrepo._absolute("....x", "a.b.c", False), "x")
