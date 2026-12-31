# AI Skills

AI Skills are versioned agent packages that employees can access through Claude via MCP. Upload a skill package, assign it to departments, and it becomes available to employees with access to one of them.

---

## What is a Skill?

A Skill is a packaged capability — a custom agent, a specialized prompt, or a tool bundle — that your organization develops and distributes through Arkon. Think of it as an internal app store for AI capabilities.

Examples:
- A **document generator** that fills in report templates from structured input
- A **contract reviewer** trained on your organization's legal standards
- A **customer profile builder** that pulls from your CRM data format
- A **translation agent** calibrated to your industry's terminology

Skills are uploaded as packages, versioned, and assigned to departments. When a scoped employee connects via MCP, their permitted skills are available to Claude automatically.

---

## Uploading a Skill

**Admin Portal → Skills → Upload Skill**

Required:
- **Name** — human-readable skill name
- **Slug** — URL-safe identifier (e.g. `document-generator`)
- **Package file** — the skill package (format depends on your implementation)
- **Description** — what this skill does

Optional:
- **Department scope** — restrict to specific departments (no departments = visible to everybody, administrators only)
- **Knowledge type** — associate the skill with a knowledge category

The background skill worker processes the uploaded package. Status progresses: `pending` → `processing` → `active`.

---

## Versioning

Every skill has a version history:
- `current_version` — active version number (integer)
- Each upload or update creates a new `SkillVersion` record with a version hash and storage path
- Changelog notes are optional but recommended

To release a new version:
**Admin Portal → Skills → [skill name] → Upload New Version**

Old versions are preserved. Rolling back to a previous version is available from the version history panel.

---

## Access control

Skills have no knowledge type. The grants of a person decide ([ACCESS-CONTROL.md](ACCESS-CONTROL.md)):

- **See and use:** any grant in one of the departments of the skill. A skill without department is visible to everybody.
- **Upload, change, delete, review contributions:** "View and upload" for at least one type in **every** department of the skill, and the role knowledge manager. Only administrators change a skill without department.
- A contribution to an existing skill never changes its departments.

---

## Skill visibility in MCP

When an employee connects Claude via MCP:
1. Arkon reads their role and grants
2. Skills accessible to this employee are included in the MCP context
3. Claude can reference and use these skills in conversation

Skills that are `processing`, `deprecated`, or `archived` are not surfaced in MCP.

---

## Skill lifecycle

```
Upload package
    │
    ▼
status: pending
    │
    ▼ (skill worker processes)
status: processing
    │
    ▼
status: active  ──→  available in MCP for scoped employees
    │
    ├── Update version  ──→  new SkillVersion, current_version bumped
    │
    ├── Deprecate  ──→  status: deprecated (no longer surfaced in MCP)
    │
    └── Archive  ──→  status: archived (hidden from lists)
```

---

## API reference

| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/api/skills` | List skills (those the user may see) |
| `POST` | `/api/skills/upload` | Upload a new skill package |
| `GET` | `/api/skills/{id}` | Get skill details |
| `PATCH` | `/api/skills/{id}` | Update skill metadata |
| `DELETE` | `/api/skills` | Delete skills (bulk) |
| `GET` | `/api/skills/{id}/versions` | List version history |
