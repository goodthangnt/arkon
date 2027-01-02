# Access Control

An administrator decides for each account what it can see and change. Two things count:

1. the **role**, and
2. the **grants**: a list of pairs of department and knowledge type, each with **View** or **View and upload**.

Nothing else gives access. Belonging to a department is stored as information about a person; it gives no right.

An MCP key has exactly the rights of the person it belongs to. A change applies to the next request of the portal and of every connected AI client. Nobody has to renew a key or sign in again.

---

## Roles

| Role | What it can do |
|---|---|
| **Viewer** (`viewer`) | Reads what its grants cover. Changes nothing in the knowledge base, whatever its grants say |
| **Contributor** (`contributor`) | Reads what its grants cover. Sends documents where a grant says "View and upload"; each one waits until somebody else approves it. Changes nothing else |
| **Knowledge manager** (`knowledge_manager`) | Reads what its grants cover. Uploads, edits, deletes and reviews where a grant says "View and upload", including the documents of contributors |
| **Administrator** (`admin`) | Everything, without grants |

Only administrators manage accounts and grants, departments, knowledge types, other people's MCP keys, the audit log and the settings.

An upload grant of a viewer is stored but counts as View. It applies as soon as the role becomes contributor or knowledge manager.

---

## Give someone access

1. Create the departments and knowledge types if they are missing.
2. Open **Employees**, then **Edit** on the person. Choose the role.
3. In the table under **Access rights**, choose **View** or **View and upload** for each department and type. The last column sets all types of a department.
4. Under **AI skills**, switch off single skills that this person should not use. All others that the rights cover are on.
5. Save. The change is in the audit log.

**Departments → People** shows everybody with access to a department.

Example: a sales manager who maintains the sales policies and only reads the price lists gets the role knowledge manager, *View and upload* on Sales / Policy, and *View* on Sales / Price list. Other departments and types do not appear for this person, neither in the portal nor in an AI client.

---

## What a grant covers

| Object | See it | Change it |
|---|---|---|
| **Document** | View on **one** of its departments together with its type | Upload on **all** of its departments, with its type |
| **Document without department or type** | Administrators only | Administrators only |
| **Wiki page** | View on **every** type of the page, in its department | Upload on every type of the page, in its department |
| **Wiki page without department or type** | Administrators only | Administrators only |
| **Draft of a page** | Like the page: right to upload there, or being the author and still seeing the page | Right to upload there. Only administrators can approve their own draft |
| **Document that waits for approval or was refused** | Its sender, and everybody with upload on all of its departments with its type | The sender, before the approval; and those with upload there |
| **Skill** | View on **one** of its departments together with its type | Upload on **all** of its departments, with its type |
| **Skill without department and type** | Everybody who can sign in | Administrators only |
| **Skill with a department but no type** | Administrators only, until one of them chooses the type | Administrators only |
| **Skill switched off for an account** | Not this account | Not this account |

Details that follow from this:

- **Moving a document** to other departments or another type needs the right to upload at the old and at the new place. If its text is also in wiki pages that it shares with other documents, those pages stay where they are. The portal lists them and asks before it moves the document.
- **Two types never mix by themselves.** The compiler does not write a document into a page of another type; it creates a page of its own. Only a person who may upload both types can put them on one page.
- **Changing the type of a document** keeps the old type on a page that also holds other text: from another document, from a person, from a draft, or from a document that was deleted or moved. Such a page then has both types, and only people with both can see it.
- **Skill changes**: nobody except an administrator can approve their own proposal.
- **The wiki index** is made for each reader from the pages this person can see. The wiki log and the lint report are for administrators only.
- **Deleting** a department or knowledge type that is still in use is refused. Deleting an unused one removes its grants. The slug of a type cannot change, because pages and documents refer to it.
- **Deleting a wiki page** does not change the text of other pages. Restoring an old version is for administrators only.

---

## Documents of contributors

1. A contributor uploads a file or an address. It gets the state **Awaiting approval**. The knowledge managers who may upload to all of its departments, and the administrators, get a notification.
2. A reviewer opens the original file in the document list and then approves or refuses it. A refusal needs a reason, which the sender reads.
3. After the approval the document is processed like any other upload. After a refusal the sender can change title, department and type, and send it again, or delete it. To replace the file, delete the document and upload the new one.

Before the approval no AI reads the document, no address is opened, and nobody else finds it: not in the list, in search, in numbers or through MCP. A document for two departments needs a reviewer with the right in both; if there is none, an administrator decides. Nobody except an administrator approves the own document, also not after a change of role.

The approval of very long documents (**Review size**) stays a second step for knowledge managers and administrators.

---

## What people see without a right

- An object outside a person's rights does not exist for this person: the answer is the same as for something that was never there (`404`).
- An object that is visible but not changeable answers a change with `403`. The portal does not show the button.
- **Links to pages that a person cannot see** appear as `…`, without title. In the editor they are written as `[[restricted/…]]`. Leave these marks in the text: when the page is saved, the original links come back. A link to a page that does not exist looks the same, so nobody can find out which hidden pages exist.
- An account without grants signs in normally and is told to ask an administrator.

Two limits remain. The name of a hidden page or skill cannot be used again, which shows that the name is taken. A person who may edit a page and guesses a link to a hidden page exactly, word for word, can confirm the guess.

A download link for an original file is valid for one hour. A link that was opened or copied before a right was removed keeps working until then.

---

## MCP

The tools apply the same rules. See [MCP.md](MCP.md#rights-in-mcp).

---

## No administrator can sign in

The operator of the server can make an existing account an active administrator:

```bash
docker compose exec api python -m app.scripts.restore_admin person@example.org
```

The change is in the audit log. The password stays the same.

---

## Upgrade from the older permission system

Migration `037_access_grants` replaces permission strings, custom roles and access by membership. For each account it creates grants for the departments the account belonged to, limited to the knowledge types that these departments use at that moment. Look at the result before the upgrade; this command only reads:

```bash
python -m app.scripts.preview_access
```

Afterwards, documents without department or type are visible to administrators only. Before, everybody could see them.

Migration `038_contributor_skill_rights` adds the contributor, the knowledge type of skills and the skills switched off per account. It changes no right of an account. `alembic downgrade 037_access_grants` makes contributors viewers and turns documents that nobody approved into failed ones without a knowledge type, which only administrators see. The older version has no knowledge type for skills and no switch per account: a skill opens to everybody with a right in its department. Delete skills that must stay limited before the downgrade.

Migration 037 can be reversed with `alembic downgrade 036_verbatim_sources`. The older version knows no grants per type, and **every knowledge manager is unrestricted there**. Keep the portal closed to users until the accounts have been reviewed.

---

## For developers

All decisions are in [`app/services/access.py`](../app/services/access.py): `access_of(employee)` for one object, and SQL conditions such as `document_clause` and `page_clause` for lists. Routers, MCP tools, notifications and background jobs use these functions and never test roles or grants themselves. `tests/access` checks every role, department, type and way in, and searches all answers for text of hidden objects.

| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/api/auth/me` | Role and effective grants of the signed-in person |
| `POST` / `PUT` | `/api/employees`, `/api/employees/{id}` | Account with `role`, `grants` (`department_id`, `knowledge_type_id`, `can_upload`) and `blocked_skill_ids`. A list replaces the stored one; leave it out to keep that |
| `POST` | `/api/sources/{id}/approve-upload`, `/api/sources/{id}/reject-upload` | Decide about a document of a contributor; a refusal needs `reason` |
| `POST` | `/api/sources/{id}/resubmit` | Send a refused document again |
| `GET` | `/api/sources/selectable` | The documents of a filter that the signed-in person may change or delete. Bulk actions of the portal then send one request for each document, and each one checks the rights |
