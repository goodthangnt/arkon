# AI Skills

A skill tells an AI assistant how your organization does a kind of task. Upload it, choose its departments and knowledge type, and connected assistants can read it through MCP.

---

## What is a skill?

A skill is a ZIP package with a file `SKILL.md` and, if needed, more text files. Facts such as prices belong in documents and the wiki; the skill says how to use them.

Examples: advising customers on prices, drafting a standard letter, checking a contract against a list, comparing two regulations.

```markdown
---
name: price-advice
description: "How to advise customers on prices and packages. Use for questions about prices, new installations, prepayment and offers."
---

# Price advice

1. Always search the knowledge base first …
```

The assistant chooses a skill by its **description** alone. Say what it is for and name the words that people use in such questions. Only the first 600 characters are shown.

Limits for an upload: 100 files, 10 MB unpacked. Assistants read text files only, up to 50,000 characters of each. Nothing in a package is executed.

---

## Uploading a skill

**AI Skills → Upload Skill**: choose the ZIP files, then departments **and** knowledge type. The name of the file becomes the name of the skill. An administrator can also leave out both, and everybody gets the skill. A package with the name of an existing skill becomes its next version and leaves departments and type as they are; change those with **Edit**.

Uploads by an administrator are processed at once. Those of a knowledge manager are a contribution that another person approves.

| State | Meaning |
|---|---|
| `processing` | A new version is being read. An earlier version stays in use meanwhile |
| `active` | In use |
| `archived` | Not in use, for example because the first upload failed. Upload the package again |
| `deprecated`, `deleting` | Not in use |

If the upload of a new version fails, the version before stays in use. The log of the skill worker has the reason.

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

A skill follows the same grants as a document ([ACCESS-CONTROL.md](ACCESS-CONTROL.md)):

- **See and use:** View on one of its departments together with its knowledge type. A skill without both is for everybody.
- **Upload, change, delete, review contributions:** the role knowledge manager and "View and upload" on all of its departments with its type. Only administrators change a skill for everybody.
- **Switched off for one account:** an administrator does this in **Employees → Edit → AI skills**. The skill is then gone for this account, in the portal and in MCP. The choice stays stored while the account is an administrator, who has every skill.
- A contribution to an existing skill never changes its departments or type.

---

## Skills in MCP

Two tools give skills to an assistant, see [MCP.md](MCP.md#list_skills): `list_skills` with names and descriptions, and `read_skill` with the text. Rights are read with every call.

An assistant does not have to call them by itself. If it overlooks a skill, name it in the system prompt of your client, for example: *Before advising on prices, read the skill `price-advice` with `read_skill`, then search with `search_wiki`.* Some clients ignore the instructions that an MCP server sends, so this line is the safe way.

---

## Skills in the chat

The chat can read every skill that the person may see, but the model decides whether it does. To make the text of a skill apply to every question, an administrator offers it as an answer style, see [CHAT.md](CHAT.md#for-administrators).

---

## API reference

| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/api/skills` | List skills (those the user may see) |
| `POST` | `/api/skills/upload` | Upload a new skill package |
| `GET` | `/api/skills/{id}` | Get skill details |
| `PATCH` | `/api/skills/{id}` | Update skill metadata |
| `DELETE` | `/api/skills/{slug}` | Delete a skill |
| `GET` | `/api/skills/{id}/versions` | List version history |
