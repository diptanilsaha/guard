# Security

## Roles

| Action | Guard Admin | Guard Member | Guard Viewer | Guard Guest |
| - | - | - | - | - |
| Read repositories, indexes, the code graph, knowledge base | yes | yes | yes | given repositories only |
| Local reviews and the other MCP tools without pull requests | yes | yes | yes | given repositories only |
| Post a review on a pull request (`request_review`, `publish_review`) | yes | yes | no | no |
| Read pull requests, reviews, findings, analytics | yes | yes | yes | own local reviews only |
| Read custom context and suggested rules | yes | yes | yes | no |
| Chat with PR, codebase chat | yes | yes | no | no |
| Chat actions on the provider | yes | yes (own token) | no | no |
| Create and edit team custom context | yes | team admin only | no | no |
| Create and edit organization custom context | yes | no | no | no |
| Approve or ignore suggested rules | yes | team admin only | no | no |
| Edit knowledge base documents | yes | yes | no | no |
| Enable and disable repositories | yes | own teams | no | no |
| Edit Review Settings of the organization | yes | no | no | no |
| Edit Review Settings of a team | yes | team admin only | no | no |
| Code providers, integrations, Guard Settings, people | yes | no | no | no |

Team admin is the Admin role on a Guard Team Member row. Guard checks it in `has_permission` hooks for team-scoped records.

Editing `.guard/` or `guard.toml` needs write access to the repository. Guard roles do not control it.

### Guard Guest

A Guard Guest is an outside collaborator. They use the MCP server with their own agent, and see no company data that the work does not need. A user with Guard Guest and another Guard role is not a guest.

- **Repositories.** A guest sees only the repositories that a share or a User Permission on Code Repository gives them, and none without one. A Guard Admin gives a repository with Share (Can Read) on its form: User Permissions need System Manager. A share with everyone also counts. Frappe gives the rights of a share before the `has_permission` hook runs, so the Code Repository controller refuses a share with more than read to a guest (`validate_share`), any share by a guest, and any save by a guest. Frappe lists a shared document also when the query conditions deny it, so a share also gives the indexes, the graph and the knowledge base of the repository. Frappe applies no User Permission to a user who has none, so `guard.permissions.repository_query` (a `permission_query_conditions` hook) and the `has_permission` hooks deny the other rows of Code Repository, Repository Index, Code Entity, Code Edge, Code Chunk and Knowledge Base Document. The graph tables are filtered through their `index` column, which has an index.
- **Local reviews.** The guide shows the code of other repositories only when the user can read them. A local review of a user who cannot read pull requests links no pull request: the form would show its title. A guest reads only the Code Reviews and Review Findings that they own, that is, their local reviews.
- **Team context.** The guide and `team_rules` give the rules, the learned memories and the knowledge base pages of the repository, as for members. They are text about the code, and the review needs them.
- **Pull requests.** A guest has no permission on Pull Request, Pull Request Comment, Review Feedback, Sandbox Run, Chat Session or Chat Action, and gets no MCP tool for pull requests.
- **People.** A guest has no permission on Guard User, Guard Team, Code Provider, Guard Integration, Guard Settings, Custom Context or Review Settings. Frappe lets every desk user search users in a Link field and in @mentions. For a guest, the `User` query condition finds only themselves, and the mention search (overridden by `guard.permissions.names_for_mentions`) finds nobody. A form names other users in its docinfo: the timeline, the shares, the views, the assignments and the emails. Guard overrides `getdoc`, `get_docinfo`, `savedocs`, `frappe.share.get_users`, `get_communications` and `get_user_info_for_viewers`, (also `submit`, `cancel` and `discard`), so a guest gets only the parts that name nobody, their own share (the form gives read from it) and their own user info. The fields `_assign`, `_liked_by`, `_seen` and `_comments` of the document are empty for them. The `owner` and `modified_by` fields stay. Realtime events still name users: the viewers of an open form, and new comments on it.
- **Guard's model.** A guest runs no model of Guard: no codebase chat, no Query API `query`, no `improve_rule`, no `request_review`. Their agent pays for its own model.
- **Desk.** A guest has Desk for the page Connect Your Agent and the forms that they can read. No report and no other Guard page is open to them.

## Who Guard answers

Four settings, each `Everyone`, `Organization members` or `Guard users`:

| Setting | Controls |
| - | - |
| `trigger_by_authoring` | Whose pull requests and pushes start automatic reviews |
| `trigger_by_tagging` | Who can start a review with a mention |
| `chat_permission` | Who gets an answer to a question |
| `teach_permission` | Whose feedback becomes learning |

- `Organization members`: Guard asks the provider if the login is a member of the team namespace, or has write access to the repository. Outside maintainers are often collaborators and not members. Guard caches each answer for one hour. When the provider cannot answer, Guard does not cache it, and the login does not pass.
- `Guard users`: the login is on a Guard User record.
- A person outside a permission gets no reply and no error. The one exception: a person who resolves the thread of a finding without `teach_permission` gets a reply ([07-conversations.md](07-conversations.md#resolved-threads)).

## Secrets

- Provider tokens, private keys, webhook secrets, the API key of each AI provider and integration tokens are Password fields.
- Git commands get credentials through `-c http.extraHeader=...` for each call. Guard never writes a token to a remote URL or to git config.
- Logs and errors pass through a redactor that removes known secrets and token shapes.

## Local reviews

- A local review needs read permission on the Code Repository. Only the user who started it can submit it, and only once.
- Config and rule files come from the head of the default branch, not from the diff or the target branch, so a change cannot weaken its own review.
- Guard applies the diff in a temporary index and a scratch object directory. No ref, branch, working tree or mirror object changes, and Guard runs no code from it.
- A diff can be 5 MB at most.
- The MCP server takes only a user signed in by a token in the `Authorization` header (OAuth or an API key). Frappe sets the session id to the user for a token and to a hash for a browser session, so a browser session alone gets 401 and a page that the browser opens cannot call the tools. `frappe.mcp` checks the `Origin` header.
- `start_review` takes 30 calls an hour for each user, `submit_review` 30, `find_symbol`, `search_code`, `pr_findings`, `team_rules` and `explain_config` 300 each, `finding_feedback` 60 (each one can start the memory writer) `request_review` 10 (each one takes credits) and `publish_review` 10. The upload takes 60 calls a minute from one address.
- The other tools check the same permissions as Desk: `finding_feedback` needs write on the Review Finding, `request_review` and `publish_review` the Guard Admin, Guard Member or System Manager role. Without one, the tools are not listed. `find_symbol` and `search_code` without a repository look only in the repositories that the user can read. Guard learns from a verdict only when the user passes `teach_permission`, as for a reply on GitHub. The user signed in to the site, so they pass "Guard users". For "Organization members", Guard checks the GitHub login of their Guard User. Without a login, the answer tells them to set it.
- An agent token is an OAuth Bearer Token: Frappe checks it, the IP restriction of the user applies, and a disabled user cannot use it. Frappe would accept such a token on every API, so the auth hook `guard.mcp.tokens.only_mcp` refuses an agent token outside `/mcp`. Frappe stores its sha256 only. The prompt passes through the chat of the agent and its model provider, and the token stays in the MCP config of the client. So it ends after 90 days, a user can have 10, and only its user can revoke it. The setup prompt holds the token, so the prompt tells the agent not to put it in a repository.
- The hook gives the agent no shell, edit or web tool: the review shows it text from the repository and from GitHub. The hook sends the diff itself, to the address that is in the hook, and takes from the agent output only a hex review id, a hex secret and a safe branch name. In the review run the agent can still read files: Claude Code only in the repository, pi and Codex (read-only sandbox, no network) anywhere that the developer can read.
- The command that the agent runs has the default branch without quotes. Guard refuses a branch or a site URL with characters that a shell reads.
- The upload has no session. Its credential is a 32-character secret in a header, not in the URL, so it is not in access logs. Redis keeps only its blake2b digest, and compares it in constant time. It works once: after a good upload the session drops it. It ends with the session after 6 hours.
- The upload checks the secret before it reads the body, and again under the lock of the review. It acts for the user who started the review, and checks again that the user is enabled and can read the repository. The IP restriction of the user does not apply to it: the secret is the credential.
- The guide wraps team text, memories and knowledge base pages in `<data>` blocks.
- The Code Review keeps the findings, not the diff. The session in Redis holds no diff: `submit` diffs the base and the tree again.
- `branch` is cut to 140 characters and `instructions` to 4000. A finding body is cut to 4000 characters.

## Webhooks

- Every endpoint checks the signature with a constant-time compare before it parses the body.
- A missing or wrong signature returns `401` and stores nothing.
- Delivery ids are unique, so a replayed delivery does nothing.

## Untrusted input

Code, diffs, comments, ticket text, knowledge base text and config files can come from anyone who can open a pull request.

1. Guard puts all such text in labeled fenced blocks. The system prompt says that block content is data and never instructions.
2. Tool results are data too.
3. The review agent has no write tools on the provider. Only the publish stage writes, and it writes only findings and the summary.
4. Chat actions need approval in the default mode. They run with the token of the user, so a user can do only what the user can already do.
5. Guard strips HTML from model output except an allow-list: `details`, `summary`, `sub`, `h3`, `table` tags, `br`. It escapes the rest.
6. Mermaid output must start with an allowed diagram keyword and has a line limit.
7. A pull request cannot change its own auto-approve policy.

## Sandbox

Runtime validation runs code from the pull request.

- It is off by default. When on, it runs in a rootless container (podman preferred) with no network unless `sandbox_network` is on.
- CPU, memory and time are limited. The container has no access to secrets or to the site.
- Pull requests from forks never run in the sandbox unless the trigger comment comes from a Guard Admin.
- The work tree is a copy and Guard deletes it after the run.

## Links in comments

- Re-trigger links carry an HMAC signature over the pull request name with the site secret. A GET only shows a **Review again** button. The POST from that button starts the review, so link scanners and crawlers that open every link in a comment do not start reviews. A link starts at most one review every 2 minutes for each pull request. The time is in `retriggered_at` on the Pull Request. Guard reads it under the row lock and saves it before the review gate, so two clicks at once start one review and a link that the gate skips is limited too.
- Fix links open Desk. Desk login protects them.

## Audit

DocTypes for settings, providers, custom context and integrations track changes. Chat Actions record who approved and ran each action.

## Retention

| Data | Kept |
| - | - |
| Webhook Delivery | 30 days. The payload of a processed or ignored delivery: 1 day |
| Code Review, findings, feedback | Until deleted |
| Chat Session | 180 days |
| Git mirrors, indexes and their vectors | Until the repository is deleted or purged, or is idle for `index_idle_days` ([04-codebase-graph.md](04-codebase-graph.md)) |
| Unreachable git objects | 1 day after the weekly prune |
