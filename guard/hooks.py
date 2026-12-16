app_name = "guard"
app_title = "Guard"
app_publisher = "Sabu Siyad"
app_description = "AI assisted code reviews and automatic pull request reviews"
app_email = "hello@ssiyad.com"
app_license = "mit"

# Send non-GET requests for this app's endpoints as native `application/json`
# bodies instead of form-encoded, per-key JSON-stringified values.
use_json_request_body = True

export_python_type_annotations = True
require_type_annotated_api_methods = True

# Guard has no portal: every Guard role has desk access. Website Users get none of its methods,
# also not the replacements of Frappe's desk methods in `override_whitelisted_methods`.
enforce_website_user_check = True

# Agent tokens work only on the MCP server.
auth_hooks = ["guard.mcp.tokens.only_mcp"]

app_logo_url = "/assets/guard/guard.svg"

add_to_apps_screen = [
	{
		"name": "guard",
		"logo": "/assets/guard/guard.svg",
		"title": "Guard",
		"route": "/desk/guard",
	}
]

# The MCP server of Guard at `/mcp`, and the upload of diffs for local reviews.
page_renderer = ["guard.mcp.http.Renderer"]

before_install = "guard.install.before_install"
after_install = "guard.install.after_install"
after_migrate = "guard.install.after_migrate"

scheduler_events = {
	"cron": {
		"* * * * *": [
			"guard.review.jobs.resume_waiting",
			"guard.webhooks.handler.resume_comments",
			"guard.learning.addressed.resume",
		],
		"*/5 * * * *": [
			"guard.webhooks.polling.poll",
			"guard.review.jobs.fail_dead_reviews",
			"guard.knowledge.builder.recover_stuck",
			"guard.webhooks.handler.requeue_lost_deliveries",
		],
		"17 * * * *": ["guard.review.jobs.close_stuck_checks"],
		"41 * * * *": ["guard.indexing.jobs.catch_up"],
		"53 * * * *": ["guard.review.local.remove_abandoned"],
		"*/15 * * * *": [
			"guard.learning.addressed.poll_reactions",
			"guard.api.health.check_failure_rate",
			"guard.api.health.check_storage",
		],
		"0 */6 * * *": ["guard.knowledge.builder.sync_stale"],
	},
	"daily": [
		"guard.webhooks.endpoint.cleanup_deliveries",
		"guard.learning.suggestions.update_rule_metrics",
		"guard.learning.memories.retire_unhelpful",
		"guard.review.checkpoint.remove_old",
		"guard.indexing.purge.daily",
	],
	"daily_long": ["guard.git.maintenance.run"],
	# These queue long jobs with their own timeouts: the default timeout of a queue is too short.
	"weekly": [
		"guard.learning.suggestions.weekly_suggestions",
		"guard.git.maintenance.run_weekly",
		"guard.indexing.jobs.compact_vectors",
		"guard.indexing.purge.weekly",
	],
}

has_permission = {
	"Custom Context": "guard.permissions.custom_context",
	"Review Settings": "guard.permissions.review_settings",
	"Code Repository": "guard.permissions.code_repository",
	"Repository Index": "guard.permissions.repository_content",
	"Code Entity": "guard.permissions.repository_content",
	"Code Edge": "guard.permissions.repository_content",
	"Code Chunk": "guard.permissions.repository_content",
	"Knowledge Base Document": "guard.permissions.repository_content",
}

# Guests list only the repositories that a share or a User Permission gives them, and the rows of
# those. They do not see other users.
permission_query_conditions = {
	**{
		doctype: "guard.permissions.repository_query"
		for doctype in (
			"Code Repository",
			"Repository Index",
			"Code Entity",
			"Code Edge",
			"Code Chunk",
			"Knowledge Base Document",
		)
	},
	"User": "guard.permissions.user_query",
}

override_whitelisted_methods = {
	"frappe.desk.search.get_names_for_mentions": "guard.permissions.names_for_mentions",
	# A guest sees no other users in a form: not in its timeline, shares, emails or viewers.
	"frappe.desk.form.load.getdoc": "guard.permissions.getdoc",
	"frappe.desk.form.load.get_docinfo": "guard.permissions.get_docinfo",
	"frappe.desk.form.save.savedocs": "guard.permissions.savedocs",
	"frappe.desk.form.save.submit": "guard.permissions.savedocs",
	"frappe.desk.form.save.cancel": "guard.permissions.cancel",
	"frappe.desk.form.save.discard": "guard.permissions.discard",
	"frappe.share.get_users": "guard.permissions.shared_with",
	"frappe.desk.form.load.get_communications": "guard.permissions.communications",
	"frappe.desk.form.load.get_user_info_for_viewers": "guard.permissions.user_info_for_viewers",
}

default_log_clearing_doctypes = {
	"Chat Session": 180,
	"Webhook Delivery": 30,
}
