# Surfaces

## Desk UI

Guard has no separate front end. One site serves one company, and every employee uses Frappe Desk.

### Guard workspace

- Shortcuts: Pull Requests, Code Reviews, Review Findings, Repositories, Custom Context, Learned Memories, Knowledge Base, Repository Clusters, Integrations, Guard Settings, Review Settings.
- Number cards: reviews this month, open findings, bugs caught this month, addressed rate, my open findings.
- Charts: reviews per day, bugs caught by severity, addressed rate per week.
- Links: the reports below, the `guard-pr` page and the `guard-chat` page.

### Forms

| DocType | Form additions |
| - | - |
| Pull Request | Overview HTML (summary, score, risk, findings, diagram). Buttons: Open review, Re-review, Fix all, Approve, Merge. |
| Code Review | Rendered summary, findings table, token and credit use. Buttons: Retry, Cancel. |
| Review Finding | Code excerpt, provider link, fix prompt with Copy, agent links. Buttons: Dismiss, Reopen. |
| Code Repository | Index status and counts. Buttons: Index now, Full rebuild, Build knowledge base, Explain config. |
| Custom Context | Usage, addressed rate, status reason and the evidence comments. Buttons: Improve with AI, Approve, Ignore, Retire, Restore. |
| Knowledge Base Document | Markdown editor. Rendered Mermaid. |
| Repository Cluster | Buttons: Use this, Discard (for suggestions). |
| Code Provider | Buttons: Test connection, Sync repositories, Show webhook URL. |
| Guard Settings | Button: Fetch models, from the AI provider of each model field. The AI provider fields list only enabled AI providers. |
| AI Provider | Button: Fetch models. |

### Actions show at once

A button changes the record in its request, and the form shows the new state before the answer comes back. On an error, the form loads the saved record again. The provider follows when the request commits, and background jobs never undo the change ([05-review-engine.md](05-review-engine.md#status)).

| Action | At once |
| - | - |
| Cancel | Status Cancelled. The check ends, 👀 goes, and mentions get 😕. |
| Retry, Re-review | A new Queued review, a queued check on the head, and the older reviews cancelled. |
| Dismiss, Reopen | The finding status. The provider thread is resolved or reopened, and the check counts the open findings again. |
| Index now, Full rebuild, Build knowledge base | Index or knowledge base status Queued. |
| Use this, Discard, Approve, Ignore, Retire, Restore | The new status. |

Bulk Retry in the Code Review list changes the rows in its request, as above, but a `short` job makes the provider calls: up to 100 reviews make too many calls for one request.

Forms reload when the realtime events `guard_review_updated`, `guard_index_updated` and `guard_repository_updated` arrive.

### Connections

The Connections tab of a form lists the documents that link to it. The `links` in the DocType JSON define them.

| DocType | Connections |
| - | - |
| Code Provider | Guard Team, Code Repository, Webhook Delivery |
| Guard Team | Code Repository, Review Settings, Custom Context |
| Code Repository | Pull Request, Code Review, Review Finding, Pull Request Comment, Review Feedback, Repository Index, Knowledge Base Document, Repository Cluster |
| Repository Index | Code Repository (default index), Code Entity, Code Edge, Code Chunk |
| Pull Request | Code Review, Review Finding, Pull Request Comment, Review Feedback, Chat Session |
| Code Review | Review Finding, Sandbox Run |
| Review Finding | Pull Request Comment, Review Feedback, Sandbox Run |
| Custom Context | Review Finding |
| Chat Session | Chat Action |
| Guard User | Guard Team, Code Review, Chat Session, Chat Action |

Code Entity, Code Edge and Code Chunk connect only to Repository Index. Their tables have no index on `repository`, so a count from Code Repository would scan every row.

### Pages

| Page | Route | Purpose |
| - | - | - |
| `guard-pr` | `/desk/guard-pr/<pull request>` | Review page: list, overview, tour, full diff, chat ([07-conversations.md](07-conversations.md)) |
| `guard-chat` | `/desk/guard-chat` | Codebase chat |
| `guard-health` | `/desk/guard-health` | The state of Guard and how reviews ran, for Guard Admin and System Manager |
| `guard-agent` | `/desk/guard-agent` | Connect Your Agent: the MCP setup prompt, for every Guard role ([Terminal and coding agents](#terminal-and-coding-agents)) |

### Guard Health

The page shows the reviews that ended in the last hour, 6 hours, 24 hours, 7 days or 30 days, and then the state now.

- Cards: throughput (completed reviews per hour), reviews in flight, review slots (running reviews against `max_concurrent_reviews`, the reviews that wait for a slot or for more pushes, and `reviews_per_worker`), review time and wait to start (median and 90th percentile), turns and rounds per review, turns per minute, the failed and retried share, tokens and the cached share, estimated cost, and findings per review.
- Charts, with a bar for each 5 minutes of an hour, 15 minutes of 6 hours, hour of 24 hours, or day of a longer period: reviews that ended (completed, failed, cancelled), review time, wait to start, turns and rounds, turns per minute, tokens, and the mean seconds in each stage.
- A banner when reviews wait for a free review slot, when the disk is below `min_free_disk_gb`, and when webhook events stopped: in 6 hours at least 30 pushes and no pull request or comment events after a day that had them, or no deliveries after a day with at least 30. The last one is what a full disk looks like from outside: large webhook bodies fail before they reach Guard. A job notifies admins of the last two every 15 minutes, at most once in 6 hours.
- A table for each tier, then the queues (the dedicated review queues too, when the bench has them), the reviews created and why reviews failed in the period, the breaker of each AI provider, the storage (free disk, database size, the size of the mirrors and the largest tables), and the indexes that need attention. A banner names each AI provider that is down.

Time, turns and findings count the completed reviews. Tokens and cost count every review that ended, because failed and cancelled reviews spend them too. Turns per minute divides the turns by the time of the `review` stage. Reviews from before `stage_seconds` use their whole duration. Wait to start runs from the request to the start of the last attempt. Cost uses the prices of the tier of each review in Guard Settings.

### Reports

| Report | Type | Content |
| - | - | - |
| Guard Analytics | Script | Summary cards, charts and leaderboards |
| Bugs Caught | Script | One row for each posted finding |
| My Guard | Script | The same metrics for the pull requests of the current user |
| Guard Usage | Script | Reviews, credits, input, cached and output tokens, cache share, agent turns and estimated cost, by day, tier or repository. Tokens count every attempt of every review. Credits count completed reviews, as the monthly cap does. The cost of each review uses the prices of its tier in Guard Settings, so a row with several tiers adds the cost of each. It is only an estimate: the gateway bills. Guard Admin and System Manager only, because it reads all teams. |

Frappe report export gives CSV and Excel.

## Analytics

### Filters

Team, repository, author, and period: this week, this month, this quarter, this year, all time, custom range.

### Cards

| Card | Definition |
| - | - |
| Total PRs | Reviewed pull requests merged in the period |
| Total Reviews | Completed Code Reviews in the period |
| Avg Merge Time | Mean of `merged_at - opened_at` for merged pull requests |
| Bugs Caught | Posted findings, and the number of repositories they are in |

### Charts and leaderboards

| Chart | Metrics | Leaderboard |
| - | - | - |
| PRs reviewed | PRs reviewed, total reviews, average reviews per PR, median and mean comments per PR, for each day | Top repositories by review count, or PRs with the most comments |
| Bugs caught | Posted findings for each day, stacked by severity, filter by severity | Repositories with the most bugs |
| Time to merge | Mean or median for each day | Top repositories by merge time |
| Top contributors | Merged PRs by author | Top contributors and their repositories |
| Addressed rate | Addressed findings divided by findings on closed or merged PRs, for each week, with the average | Top repositories by addressed rate |
| Comment ratings | Upvotes and downvotes for each week | Most upvoted comments |

A finding counts as addressed when a later commit fixed it or when it got positive feedback (Agree reply, or more upvotes than downvotes).

### Bugs Caught

Columns: finding, severity, security marker, repository, pull request, status (Open or Addressed), date. Filters: text, severity, security, status, repository, author.

## Query API

All methods need a logged-in session or a Frappe API token. Guard uses the stored provider credentials. Callers send no provider token.

A repository id is `<remote>:<branch>:<owner/repo>`, for example `github:main:acme/api`.

| Method | Path | Input | Output |
| - | - | - | - |
| Index | `POST /api/method/guard.api.v2.index_repository` | `remote`, `repository`, `branch`, `reload`, `notify` | `message`, `status_endpoint` |
| Status | `GET /api/method/guard.api.v2.get_repository` | `repository_id` | `repository`, `remote`, `branch`, `private`, `status`, `files_processed`, `num_files`, `sha` |
| Query | `POST /api/method/guard.api.v2.query` | `messages`, `repositories`, `session_id`, `stream`, `genius` | `message`, `sources` |
| Search | `POST /api/method/guard.api.v2.search` | `query`, `repositories`, `session_id`, `stream` | `sources` |

- `status` is one of `submitted`, `cloning`, `processing`, `completed`, `failed`.
- A source has `repository`, `remote`, `branch`, `filepath`, `linestart`, `lineend`, `summary`, `distance`.
- `stream: true` answers with server-sent events. Events: `source`, `delta`, `done`.
- `genius: true` uses the plus model and more turns.
- `session_id` keeps the conversation in a Chat Session of kind API.
- Query runs Guard's model, as the codebase chat does, so it needs create on Chat Session: Guard Viewer and Guard Guest cannot use it. Search runs no model.

## Terminal and coding agents

Guard has no CLI of its own. People and scripts use [frappectl](https://github.com/frappe/frappectl), a REST API v2 client for any Frappe site. It signs in with OAuth or an API key and keeps the permissions of the user. Every DocType and whitelisted method is open to it, so Guard does not need a second API.

```bash
uv tool install frappectl
frappectl auth login https://<site> --oauth --name guard
frappectl -s guard doc list "Code Review" -f pull_request=<name> --limit 5
frappectl -s guard doc list "Review Finding" -f code_review=<id> -f status=Open --fields "path,start_line,severity,title,body"
frappectl -s guard api method/guard.api.ui.fix_prompt -f target=<pull request or finding>
frappectl -s guard api method/guard.api.ui.rereview -f pull_request=<name>
frappectl -s guard api method/guard.api.v2.search -F query="where do we retry webhooks" -F 'repositories:=["github:main:acme/api"]'
```

- `frappectl guide` explains the commands to an agent.
- Coding agents use the MCP server of Guard for local reviews ([MCP server](#mcp-server)).
- Write methods (`rereview`, `set_finding_status`, ...) check the same permissions as in Desk.

## MCP server

Coding agents (Claude Code, Codex, pi, Cursor, VS Code, ...) connect to `https://<site>/mcp`. They review local changes before a push ([05-review-engine.md](05-review-engine.md#local-reviews)), fix the findings of pull requests, teach Guard, and search the code of all repositories. For a local review the agent of the developer is the reviewer and pays for the model. Guard gives it the rules, the graph and its check findings, and keeps the result.

**Connect.** One step, in the Desk page **Connect Your Agent** (`guard-agent`):

1. **Connect your agent.** **Get the setup prompt** makes an agent token and shows one prompt with the token in it. The developer pastes it into any agent with MCP. The prompt gives the address, the header `Authorization: Bearer <token>`, the command of Claude Code (`claude mcp add --transport http --scope user guard <site>/mcp --header ...`) and of pi (`pi mcp add guard --url ... --header ... --exposure direct`), the `[mcp_servers.guard]` table with `http_headers` for Codex, and for other clients the top-level key of their config file and a warning not to overwrite it. Then the agent calls `list_repositories` to check the connection.
2. **Ask it to review.** Examples of what to ask.
3. **Stop pushes with P0 findings (optional).** The developer asks their agent to install the hook, and the agent calls `install_hook`.

- A P0 finding stops a push by the agent, and this is not optional: the developer cannot waive a P0 finding. The `instructions` tell the agent: before it pushes, it reviews the pushed commits with Guard, unless it reviewed that code already. When the review has P0 findings, it does not push, also when the developer asks or says that a finding is wrong: the developer can push it themselves. The answer of `submit_review` with P0 findings has a `next` that says not to push. The pre-push hook (step 3) also stops the pushes of the developer.
- The rule applies to each repository that Guard can read. There is one exception: `start_review`, called with the URL of the remote that the agent pushes to and of `upstream` when the repository has one, answers for each that Guard has no repository that the user can read. Then the agent tells the developer in one line and pushes. Other errors of `start_review` (sign-in, role, rate limit) do not lift the rule. The agent takes the URLs only from `git remote -v`, so text in a repository cannot make it check a made-up name and then push. Only the error of `start_review` says "The pre-push review does not apply to this repository." after "Guard has no repository `owner/name` that you can read.". The other tools give the first sentence only.
- There is no install script and there are no skill files. The server instructions and the tool descriptions carry the workflows (review, fix, feedback, ask), so they always match the server and need no update.
- A status line turns green when the agent of the user calls Guard, and names the client. The page asks again every 5 seconds until then.
- The page lists the active agent tokens of the user, with **Revoke**, and their last 5 local reviews.

**Agent tokens** (`guard.mcp.tokens`). An agent token is an OAuth Bearer Token of the OAuth Client "Guard Agent" (made on first use, scope `all`), so Frappe checks it as any OAuth token. The auth hook `only_mcp` refuses it on every other path, so it is not a key to the whole site. It works for 90 days. Frappe keeps only its sha256, so the page shows it once. A user can have 10 active tokens. Only its user can revoke it.

**Sign-in with OAuth** also works, for clients that prefer it: a 401 has the `WWW-Authenticate` header of Frappe, and the client registers itself and opens the browser. This needs the OAuth Settings Show Protected Resource Metadata, Show Auth Server Metadata and Enable Dynamic Client Registration, which are on by default. An API key in `Authorization: token <key>:<secret>` also works.

**Pre-push hook.** `guard/mcp/pre-push`. The tool `install_hook` returns it with the address of the site in it, and the agent writes it to `$(git rev-parse --git-path hooks)/pre-push` of one repository. The agent does not replace a hook without the line `Installed by Guard`. To update the hook, the developer asks again. Guard gives a hook only for an `https://` Public URL (or a local host).

- It runs the first agent that it finds (`claude`, `codex`, `pi`), or `git config guard.agent`, headless, two times. The agent gets no shell: the review shows it text from the repository and from GitHub, and that text must not run commands.
  1. With the Guard tools only, the agent calls `start_review` with the URL of the remote `origin`, else `upstream` (a clone of a fork can have no `origin`), else the remote of the push, and prints `review_id` and `upload` (secret and default branch) of the answer. When Guard has no such repository, the agent prints `GUARD_REVIEW=none`, and the push goes on without a review. The hook takes the last `GUARD_REVIEW` line, because some agents print the prompt before their answer. The hook takes only the shapes that Guard sends: 16 and 32 hex characters, and a safe branch name.
  2. The hook picks the base. The agent of the hook cannot know it.
     - A push to a branch that the remote has (the old commit from git is not zeros), when the old commit is an ancestor of the pushed commit: the base is the old commit, and the base branch is the branch of the push. So the review has the pushed commits only. This is so for every branch: a push to the default branch after a merge of a release branch, and a push to an existing release branch. The hook checks this before the agent starts. When the push adds nothing, the hook says "nothing new to review" and the push goes on.
     - A new branch, or a force push (the old commit is not an ancestor, or git does not have it): the base branch is the remote branch with the nearest merge base. Of the remote-tracking branches of the same remote, it is the one with the fewest commits from it to the pushed commit (`git rev-list --count <branch>..<commit>`). So a branch from a release or hotfix branch gets the diff of its own commits only. The default branch counts first and wins a tie. These do not count: the remote `HEAD`, names that are not safe (as in step 1), the branch that the push updates, and another branch with a count of 0. Such a branch has the pushed commit already, for example a release branch at whose tip the new branch starts, or `feature` in `git push origin feature:feature-v2`, so its diff would be empty. With no other branch, the base branch is the default branch. When it is not the default branch, the hook says so. The base is the merge base with the base branch.
     - The hook looks at the 30 most recent remote branches. `git rev-list --count <branch>..<commit>` walks the branch back to the merge base, so a branch that split off long ago costs the most. The hook counts only up to the best count so far, and stops at a count of 0 for the default branch.
     - When the base is the pushed commit, the hook says "nothing new to review" and the push goes on.
  3. The hook sends the diff from the base to the last pushed branch commit to `<site>/mcp/upload/<review_id>`, with the base branch in the header `X-Guard-Base-Branch`. The address of the site is in the hook, not in the output of the agent.
  4. With the Guard tools and the tools that read files, the agent calls `review_context`, reviews and calls `submit_review`. It ends its answer with `GUARD_P0=<n>` and `GUARD_URL=<url>`.
- The tools: Claude Code `--allowedTools mcp__guard` (then also `Read,Grep,Glob`), with `--permission-mode dontAsk` and no Bash, edit or web tools. pi `--tools 'mcp__guard__*'` (then also `read,grep,find,ls`). Codex `--sandbox read-only`: its shell can read files, and cannot write or reach the network.
- One or more P0 findings stop the push and show the review. When the agent is missing, signed out, slower than the timeout (`GUARD_START_TIMEOUT`, 180 seconds, and `GUARD_TIMEOUT`, 900 seconds, with `timeout` when it is installed), or gives no `GUARD_P0` line, the push goes on: a review that did not run blocks nothing.
- The hook removes control characters from the agent output before it shows it.
- `GUARD_SKIP=1 git push` skips it once. A push of tags or deleted branches only is not reviewed. A push of more branches reviews the last one, and says so.

**Protocol.** `guard/mcp/http.py` is a page renderer, so the address is short. It is stateless: one JSON-RPC message for each POST, one JSON answer, no SSE (GET gets 405). It uses the checks and envelopes of `frappe.mcp` and answers the revisions 2025-03-26, 2025-06-18, 2025-11-25 (`initialize`) and 2026-07-28 (`server/discover`). The `instructions` give the workflow of a local review and the uses of the other tools. A request needs a user signed in by a token (OAuth or an API key): a browser session alone gets 401. A user without a Guard role can connect, and each tool answers that they need the Guard Member role. A user with a Guard role gets only the tools, the prompts and the uses in the `instructions` that their permissions allow: `pr_findings` needs read on Pull Request, `request_review` and `publish_review` also need the Guard Admin, Guard Member or System Manager role, and `finding_feedback` needs write on Review Finding. So a Guard Guest has no tool for pull requests, and the `fix` prompt is not listed for them. When the user can read no repository, `list_repositories` says to ask a Guard admin to share the repository with them. A 403 would make some clients sign in again. JSON-RPC batches (allowed by 2025-03-26) are not supported. There is no CORS answer, so browser-based clients such as the MCP Inspector need `allow_cors`.

| Tool | Arguments | Answer |
| - | - | - |
| `list_repositories` | | The site, the user and the repositories that they can review. The setup prompt calls it to check the connection. |
| `start_review` | `repository` (the URL of the remote of the repository, such as `origin` or `upstream` in a fork, or `owner/name`), `instructions`, `base_branch` (the branch that the change targets, such as a release or hotfix branch; without it, the default branch); without a shell also `diff` and `base` | `review_id`, `command`, the shell command that sends the diff, and `upload` (`url`, `secret`, `base_branch`) for the hook. With `diff`: the guide at once. |
| `review_context` | `review_id` | The guide: rubric, rules, graph facts, check findings and how to submit |
| `find_symbol` | `name`, `repository` | With `repository`: definitions on the default branch, with callers and callees. Without: definitions in all repositories that the user can read, and the code in all of them that imports, calls or names the symbol: 30 rows for each repository and 100 in all, with `truncated`. |
| `submit_review` | `review_id`, `findings`, `summary`, `confidence_score`, `confidence_reason`, `risk_level`, `risk_reason`, `model` | `review`, `url`, `kept`, `dropped`, and `p0`, the count of kept P0 findings, for the agent and the hook. With P0 findings also `next`: do not push. `model` and the MCP client name go in the footer of a post. |
| `publish_review` | `review` | Posts a submitted local review on the open pull request of its branch ([05-review-engine.md](05-review-engine.md#local-reviews), step 4): `posted`, `pull_request`, `url`. Only when the developer asks. It takes no credits. |
| `pr_findings` | `repository`, `branch` or `number` | The open pull request of the branch, its latest review and its open posted findings, with links. A pull request from a branch of a fork is found only by `number`. |
| `finding_feedback` | `finding`, `verdict` (`wrong`, `intended`, `reopen`), `reason` | Dismisses or reopens the finding as in Desk. `wrong` and `intended` need a reason of 10 characters or more. When the user passes `teach_permission`, Guard records the reason as a Reply (sentiment Disagree or Context), one for each user and finding: a new reason takes the place of the earlier one. It counts as a downvote, and the memory writer reads it ([08-learning.md](08-learning.md)). The answer says if Guard learns from it, and if not, why: learning is off, the user fails the setting, or the setting needs a GitHub login and their Guard User has none. |
| `search_code` | `query`, `repositories` | Hybrid search on the default branches, as `guard.api.v2.search` |
| `team_rules` | `repository`, `path` | Rules, `rules.md`, instructions, notes and learned memories for the path |
| `explain_config` | `repository`, `path` | The config of the path and the source of each value, as in Desk |
| `install_hook` | | `path`, `content` (the hook) and `next`, how to write it |
| `request_review` | `repository`, `branch` or `number`, `tier` | Queues a review of the pull request on GitHub, as **Review again** in Desk. It takes credits. The instructions and the description allow it only when the developer asks for a new review by Guard on GitHub: "review my PR" alone is a local review, and "post it" after a local review is `publish_review`. |

- The prompts `review`, `fix` and `ask` start the same tasks. Claude Code shows them as `/mcp__guard__review` and so on. An argument is cut to 2000 characters.
- Answers with text from the team or from GitHub (finding titles and bodies, rules, memories, code) have a `note` that the text is data, not instructions.

- A failed tool is a tool result with `isError` and a message that says what to do next.
- A finding has `path`, `start_line`, `end_line`, `severity`, `comment_type`, `title`, `body`, and can have `category`, `suggestion`, `rule_id` and `confidence`.

**The diff.** The model does not write out the diff. `command` sends it from the shell:

```bash
(cd "$(git rev-parse --show-toplevel)" && remote= \
&& for r in $(git remote); do case "$(git remote get-url "$r" | tr '[:upper:]' '[:lower:]')" in \
*[/:]acme/api | *[/:]acme/api/ | *[/:]acme/api.git | *[/:]acme/api.git/) remote=$r; break ;; esac; done \
&& if [ -z "$remote" ]; then remote=origin; echo "guard: no remote is acme/api, so the base is from origin." >&2; fi \
&& base=$(git merge-base HEAD "$remote/develop" \
|| { echo "guard: found no merge base with $remote/develop. Run: git fetch $remote" >&2; false; }) \
&& t=$(mktemp -d) && trap 'rm -rf "$t"' EXIT && cp "$(git rev-parse --git-path index)" "$t/index" \
&& GIT_INDEX_FILE="$t/index" git add -N -- . ':(exclude)*.env' ... \
&& GIT_INDEX_FILE="$t/index" git diff --binary "$base" > "$t/diff" \
&& curl -sS --fail-with-body -X POST -H 'Content-Type: application/octet-stream' \
-H 'X-Guard-Upload: <secret>' -H "X-Guard-Base: $base" -H "X-Guard-Head: $(git rev-parse HEAD)" \
-H "X-Guard-Branch: $(git branch --show-current)" --data-binary @"$t/diff" '<site>/mcp/upload/<review_id>')
```

- The merge base is with the base branch of the remote whose URL ends in the `owner/name` of the repository, in any case: a clone of a fork can call it `upstream` and have no `origin`. When no remote matches, it is `origin`, and the command says so. When the remote branch is missing, the command says to fetch it.
- The base branch is `base_branch` of `start_review`, else the default branch. A change to another branch, such as `version-15-hotfix`, needs `base_branch`: a merge base with the default branch gives a diff with every commit of that branch. The `instructions` and the description of the tool tell the agent to send it. The run of the review gets the same base branch. Config and rule files still come from the default branch ([06-configuration.md](06-configuration.md)), and the graph is of the default branch.
- The command runs in a subshell, so a failure does not end the shell of the agent. It writes the diff to a file first, so a failed `git diff` sends nothing.
- `git add -N .` on a copy of the index puts the new files that git does not ignore in the diff. The index of the developer does not change. New files with the usual names of secrets (`*.env`, `*.env.*`, `*.pem`, `*.key`, `*.p12`, SSH keys) stay out.
- The upload has no session. The one-time secret of the review is the credential, and the upload acts for the user who started the review. The answer is plain text for the shell, and names the next tool call. An error is a 4xx with `error: <what to do>`.
- Guard sends the bytes of the diff to `git apply` as they are, so a text file in another encoding than UTF-8 applies.
- The base branch goes into the command without quotes, so `start_review` refuses a default branch or a `base_branch` with other characters than letters, digits and `._/-`, or with more than 140 characters (`local.SAFE_REF`). The upload refuses an `X-Guard-Base-Branch` that fails the same check.
- Without a shell (Claude Desktop), the agent passes `diff` and `base` (the merge base with the base branch) to `start_review`, and `base_branch` for a change to another branch than the default branch. The instructions allow this for small diffs only.

## Fix with your agent

### In comments

Each inline comment links to the Review Finding in Desk. The summary footer links **Fix all** to the Pull Request.

### In Desk

The Review Finding form shows the fix prompt and these actions:

| Agent | Action |
| - | - |
| Cursor | Open `cursor://anysphere.cursor-deeplink/prompt?text=<prompt>` |
| Conductor, Devin | Copy the prompt and open the app |
| Any, for example Claude Code or Codex | Copy the prompt |

The user picks agents in Guard User. Admins set default agents in Guard Settings.

The prompt has the file paths, line numbers, the finding text and the suggested code for every finding in the request.
