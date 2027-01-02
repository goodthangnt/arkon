# MCP & Claude Integration

Arkon exposes a Model Context Protocol (MCP) server at `/mcp`. Employees connect Claude Desktop — or any MCP-compatible client — and Claude gets access to the compiled wiki, raw source documents, and AI skills, all filtered to the employee's permission scope.

---

## Connecting Claude Desktop

Arkon uses **OAuth 2.1 with PKCE** — employees authenticate through a browser login instead of manually copying tokens into config files.

### Step 1 — Add Arkon to Claude Desktop config

Locate the Claude Desktop config file:
- **macOS:** `~/Library/Application Support/Claude/claude_desktop_config.json`
- **Windows:** `%APPDATA%\Claude\claude_desktop_config.json`

Add the Arkon server — just the URL, no token needed:

```json
{
  "mcpServers": {
    "arkon": {
      "url": "https://your-arkon-server/mcp"
    }
  }
}
```

### Step 2 — Restart Claude Desktop and connect

Restart Claude Desktop. When you open a new chat, Claude will prompt you to connect to Arkon. Click **Connect** — a browser window opens with the Arkon login form.

### Step 3 — Sign in

Enter your Arkon email and password. After a successful login, the browser closes and Claude Desktop is connected. Arkon tools will appear in Claude's tool list.

> **Behind the scenes:** Arkon implements RFC 8414 (OAuth Authorization Server Metadata), RFC 7591 (Dynamic Client Registration), and Authorization Code + PKCE (RFC 7636). Claude Desktop discovers the OAuth endpoints automatically from `/.well-known/oauth-authorization-server` and handles the full flow.

---

## Connecting Claude.ai (web)

Claude.ai supports remote MCP connectors with OAuth. Go to **Claude.ai → Settings → Connectors → Add custom connector**:

| Field | Value |
|---|---|
| Name | `Arkon` |
| Remote MCP server URL | `https://your-arkon-server/mcp` |
| OAuth Client ID | *(leave blank)* |
| OAuth Client Secret | *(leave blank)* |

Click **Add** — Claude.ai will discover the OAuth endpoints and redirect you to the Arkon login form.

---

## Authentication

Every MCP request is authenticated via bearer token resolved from the OAuth flow. The token is tied to an employee identity and has exactly the rights of this person, see [Rights in MCP](#rights-in-mcp).

Tokens can be revoked at any time from the Admin Portal (**Employees → [employee] → Revoke Token**).

### Legacy: manual Bearer token (local dev / API testing)

For local development or direct API testing you can still use a token directly. Generate one from the Admin Portal (**Employees → [employee] → Generate Token**) and pass it as a header:

```
Authorization: Bearer ark_xxxxxxxxxxxxxxxxxxxx
```

Or add it to `claude_desktop_config.json` manually:

```json
{
  "mcpServers": {
    "arkon": {
      "url": "http://localhost:5055/mcp",
      "headers": {
        "Authorization": "Bearer ark_xxxxxxxxxxxxxxxxxxxx"
      }
    }
  }
}
```

> **Note:** Claude Desktop's UI does not support custom headers directly — this only works by editing the config file manually.

---

## Getting Claude to consistently use Arkon

Claude doesn't always call MCP tools automatically. Two ways to improve this:

### 1. MCP server instructions (built-in)

Arkon's MCP server already sends instructions to Claude on connect, telling it to query Arkon first before answering company-related questions. This works automatically with no setup.

### 2. Claude Desktop Custom Instructions (recommended)

In Claude Desktop, go to **Settings → Custom Instructions** and add:

```
Whenever answering questions related to the company — its processes, products,
people, departments, policies, or projects — always search Arkon first using
the search_wiki tool before relying on general knowledge.
```

### 3. Claude Desktop Project Instructions (most effective)

Create a **Project** in Claude Desktop, add Arkon as a connector within that Project, and set Project Instructions. These act as a true system prompt scoped to that project:

```
You have access to the company knowledge base via Arkon.
Before answering any question that might have a company-specific answer,
call search_wiki to check Arkon. Always cite the wiki slug or source ID
in your answer so the user can verify.
```

---

## MCP Tool Reference

Every employee has the tools for reading. The tools for changing and reviewing need the right to upload.

### Tool visibility by identity

`tools/list` is filtered per bearer token: a tool only appears in the catalog
if the caller's `ResolvedIdentity` could actually use it. This is enforced by
`ScopedToolsMiddleware` ([app/mcp/middleware.py](../app/mcp/middleware.py)).

| Caller | Visible tools |
|---|---|
| Administrator | All |
| Knowledge manager with at least one "View and upload" grant | All |
| Viewer, contributor, or knowledge manager without such a grant | Read |
| Unauthenticated / invalid token | Read, with an "Authenticate to use" hint prepended to every description |

**Visibility is a UX gate, not a security boundary.** A client may still invoke
any tool by name regardless of whether it appeared in the catalog. Per-tool
permission checks inside tool bodies (`app/services/access.py`) remain authoritative and MUST NOT be removed.

A changed right applies to the next call. Only the list of offered tools can be old
until the client reconnects.

---

### Tier 1 — Read (all authenticated employees)

#### `search_wiki`
Searches wiki pages and original documents. The results contain only what the employee may see.
With the search by passages (see [WIKI.md](WIKI.md#search)) it finds a passage by its meaning
and by its words, so document numbers such as `123/2020` are found too. A result without a
similarity score was found by its words only.

```
search_wiki(query: str, top_k: int = 10) → list of pages with similarity scores,
                                           then the text of the 3 best wiki pages
```

The page text is limited to 24,000 characters in total. A page that does not fit is
cut at a section boundary, and the answer names the sections left out, so the client
can fetch them with `read_wiki_page`.

#### `read_wiki_page`
Read the full markdown content of a specific wiki page.

```
read_wiki_page(slug: str) → page content, title, summary, backlinks, version
```

#### `list_wiki_pages`
Browse wiki pages by type or knowledge category.

```
list_wiki_pages(page_type?: str, knowledge_type_slug?: str, limit: int = 20)
```

#### `list_skills`
The skills that the employee may use, those of departments first. See [SKILLS.md](SKILLS.md).

```
list_skills() → name, slug, version and description of each skill
```

#### `read_skill`
The instructions of one skill, and the names of its other text files. Only exact names from that list can be read, up to 50,000 characters per answer.

```
read_skill(slug: str, path: str = "SKILL.md") → text
```

#### `read_wiki_index`
Get the full wiki catalog (all pages with slug, type, summary).

```
read_wiki_index() → catalog of all accessible pages
```

#### `list_sources`
Browse uploaded source documents visible to this employee.

```
list_sources(knowledge_type_slug?: str, limit: int = 20)
```

#### `get_source`
Get metadata and processing status for a source document.

```
get_source(source_id: str) → title, type, status, knowledge_type
```

#### `get_source_outline`
Get the table of contents (heading tree) of a source document.

```
get_source_outline(source_id: str) → hierarchical heading structure
```

#### `get_source_pages`
Read raw text from specific pages of a source document. Useful for exact citations.

```
get_source_pages(source_id: str, pages: str) → raw text (e.g. pages="5-7")
```

#### `list_knowledge_types`
List the knowledge types that the employee may see.

```
list_knowledge_types() → name, slug, description for each type
```

#### `get_knowledge_type_docs`
List all source documents of a specific knowledge type.

```
get_knowledge_type_docs(knowledge_type_slug: str) → documents in this category
```

---

### Tier 2 — Propose (right to upload)

#### `propose_wiki_edit`
Propose an edit to an existing wiki page. Creates a pending draft that another person reviews before it is applied.

```
propose_wiki_edit(slug: str, content_md: str, note?: str)
→ "Draft submitted. Another person will review it. Draft ID: ..."
```

Use `search_wiki()` or `read_wiki_index()` to find the right slug first.

---

### Tier 3 — Direct edit (right to upload)

#### `edit_wiki_page`
Directly edit a wiki page. The change takes effect immediately — no review step. A revision is created in history.

```
edit_wiki_page(slug: str, content_md: str, change_note?: str)
→ "Page '{slug}' updated to v{version}."
```

Use `propose_wiki_edit()` instead when another person should check the change.

---

### Tier 4 — Review (right to upload)

#### `list_pending_drafts`
List pending wiki drafts awaiting your review. `workspace_id` limits the list to one department.

```
list_pending_drafts(workspace_id?: str)
→ formatted list with draft_id, page_slug, author, created_at, note
```

#### `review_draft`
Read the full content of a pending draft alongside the current page content for comparison.

```
review_draft(draft_id: str)
→ proposed content + current page content side by side
```

#### `approve_draft`
Approve a pending draft. Optionally provide edited content before approving.

```
approve_draft(draft_id: str, reviewer_note?: str, edited_content_md?: str)
→ "Draft approved. Page updated to v{version}."
```

#### `reject_draft`
Reject a pending draft. `reviewer_note` is required — the author needs to know why.

```
reject_draft(draft_id: str, reviewer_note: str)
→ "Draft rejected."
```

---

### Tier 5 — needs_revision flow (reviewer / author)

#### `request_changes_on_draft`
Send a pending draft back to the author for revisions without rejecting it. The draft is kept and its `revision_round` will bump on resubmit.

```
request_changes_on_draft(draft_id: str, reviewer_note: str)
→ "Draft returned to author with note: ..."
```

#### `resubmit_draft`
Author resubmits a draft that was sent back. Bumps `revision_round`, snapshots the previous content + AI verdict to `wiki_draft_rounds`, flips status back to `pending`, and re-enqueues AI pre-review.

```
resubmit_draft(draft_id: str, content_md: str, note?: str)
→ "Draft resubmitted (round N). Reviewers have been notified."
```

#### `withdraw_draft`
Author withdraws their own pending or needs-revision draft.

```
withdraw_draft(draft_id: str)
→ "Draft withdrawn."
```

---

### Tier 6 — Create new pages

#### `propose_wiki_create`
Propose a brand-new wiki page. The page is created when another person approves the draft — the reviewer can override the suggested slug / title / page_type / tags before commit.

```
propose_wiki_create(
  slug, title, content_md,
  page_type="concept",
  knowledge_type_slugs=["policy"],
  scope_type="department", scope_id="<department uuid>",
  note?,
) → "Create draft submitted (Draft ID: ...). Another person will review."
```

Only administrators can use `scope_type="global"` or leave out the knowledge types.

#### `create_wiki_page`
Directly create a new wiki page without review.

```
create_wiki_page(
  slug, title, content_md,
  page_type="concept",
  knowledge_type_slugs=["policy"],
  scope_type="department", scope_id="<department uuid>",
) → "Page '{slug}' created at v1."
```

---

## Rights in MCP

A key has the role and the grants of its employee, see [ACCESS-CONTROL.md](ACCESS-CONTROL.md). They are read from the database with every call, so a change needs no new key and no new connection. A deactivated account can no longer use its key.

The tools give the same answers as the portal:

- A page, document, skill or draft outside the grants is reported as not found, in the same words as something that does not exist. No answer names a hidden department, title or number of hidden results.
- A document of a contributor that nobody approved yet is unknown to every tool, also for administrators.
- Links to pages that the employee cannot see are written as `[[restricted/…]]`. A client that edits a page must keep these marks; saving puts the original links back.
- A visible object that the employee may not change answers with "you do not have the right".

### Tokens are hashed at rest

The MCP token returned by `generate_token` is the only time the plaintext exists outside the caller. Storage:

| Column | Holds |
|---|---|
| `employees.mcp_token_hash` | `HMAC-SHA256(MCP_TOKEN_PEPPER, plaintext)`, hex |
| `employees.mcp_token_prefix` | First 12 chars of plaintext, for UI display |
| `employees.mcp_token_rotated_at` | When the current token was issued |

Verification recomputes the HMAC and looks up `mcp_token_hash`. A DB dump alone — without `MCP_TOKEN_PEPPER` — cannot forge tokens. Migration `027` zeroed every legacy plaintext token, so every user **must** rotate after deploying 0.7.2+.

### `last_connected` debounce

`verify_token` only writes `employees.last_connected` if the previous value is `>60s` old. The check is best-effort under concurrency — N simultaneous tool calls from one user can each decide to bump, but the spam is bounded by the single user's request rate, not Redis latency.

---

## Token management

| Action | Where |
|---|---|
| Generate token | Admin Portal → Employees → [employee] → Generate Token |
| Revoke token | Admin Portal → Employees → [employee] → Revoke Token |
| View active tokens | Admin Portal → Employees → [employee] → Tokens |

A single employee can have multiple active tokens (e.g. Claude Desktop + Claude.ai).

---

## Using Arkon with Claude.ai (remote MCP)

Claude.ai supports remote MCP servers. Add Arkon as a remote server with the same URL and token:

```
URL: https://your-arkon-server/mcp
Header: Authorization: Bearer ark_xxxxxxxxxxxxxxxxxxxx
```

The same tools and rights apply.

---

## Example conversation

```
Employee: What is our fire safety evacuation procedure?

Claude: [calls search_wiki("fire safety evacuation")]
        [reads wiki page concept/fire-evacuation-procedure]

Based on your organization's SOPs, the fire safety evacuation procedure is...
[synthesized answer from the compiled wiki page]

For the exact wording from the original document, I can check:
[calls get_source_outline(source_id="...")]
[calls get_source_pages(source_id="...", pages="12-14")]
```

---

## Token management

| Action | Where |
|---|---|
| View token status | Admin Portal → Employees → [employee] → Tokens |
| Revoke token | Admin Portal → Employees → [employee] → Revoke Token |
| Generate token manually | Admin Portal → Employees → [employee] → Generate Token |

Self-service: employees can also manage their own token at **Profile → MCP Token**.

---

## Troubleshooting MCP connections

| Issue | Solution |
|---|---|
| "Couldn't connect" at start of OAuth flow | Arkon server not reachable, or OAuth endpoints not deployed — verify `GET /.well-known/oauth-authorization-server` returns JSON |
| Login form shows `http://` URLs instead of `https://` | Uvicorn not started with `--proxy-headers` — ensure `X-Forwarded-Proto` is forwarded by your reverse proxy |
| "Couldn't connect" after login | Token exchange failed — check server logs for errors in `/oauth/token` |
| Tools don't appear in Claude | Restart Claude Desktop after config changes |
| "Invalid or inactive token" | Token revoked — reconnect via OAuth to get a new one |
| Tools return empty results | The person has no grant yet — see **Employees → [employee] → Edit → Access rights** |
| Connection refused | Arkon API not running or not reachable from the client network |
| HTTPS certificate errors | Configure a valid TLS certificate on your Arkon server |
| Claude doesn't use Arkon tools | Add instructions in Claude Desktop Custom Instructions or Project Instructions (see above) |
