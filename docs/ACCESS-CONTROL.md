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
| **Knowledge manager** (`knowledge_manager`) | Reads what its grants cover. Uploads, edits, deletes and reviews where a grant says "View and upload" |
| **Administrator** (`admin`) | Everything, without grants |

Only administrators manage accounts and grants, departments, knowledge types, other people's MCP keys, the audit log and the settings.

An upload grant of a viewer is stored but counts as View. It applies as soon as the role becomes knowledge manager.

---

## Give someone access

1. Create the departments and knowledge types if they are missing.
2. Open **Employees**, then **Edit** on the person. Choose the role.
3. In the table under **Access rights**, choose **View** or **View and upload** for each department and type. The last column sets all types of a department.
4. Save. The change is in the audit log.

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
| **Skill** | Any grant in one of its departments | Upload grant in every department of the skill |
| **Skill without department** | Everybody who can sign in | Administrators only |

Details that follow from this:

- **Moving a document** to other departments or another type needs the right to upload at the old and at the new place. If its text is also in wiki pages that it shares with other documents, those pages stay where they are. The portal lists them and asks before it moves the document.
- **Two types never mix by themselves.** The compiler does not write a document into a page of another type; it creates a page of its own. Only a person who may upload both types can put them on one page.
- **Changing the type of a document** keeps the old type on a page that also holds other text: from another document, from a person, from a draft, or from a document that was deleted or moved. Such a page then has both types, and only people with both can see it.
- **Skill changes**: nobody except an administrator can approve their own proposal.
- **The wiki index** is made for each reader from the pages this person can see. The wiki log and the lint report are for administrators only.
- **Deleting** a department or knowledge type that is still in use is refused. Deleting an unused one removes its grants. The slug of a type cannot change, because pages and documents refer to it.
- **Deleting a wiki page** does not change the text of other pages. Restoring an old version is for administrators only.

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

The migration can be reversed with `alembic downgrade 036_verbatim_sources`. The older version knows no grants per type, and **every knowledge manager is unrestricted there**. Keep the portal closed to users until the accounts have been reviewed.

---

## For developers

All decisions are in [`app/services/access.py`](../app/services/access.py): `access_of(employee)` for one object, and SQL conditions such as `source_clause` and `page_clause` for lists. Routers, MCP tools, notifications and background jobs use these functions and never test roles or grants themselves. `tests/access` checks every role, department, type and way in, and searches all answers for text of hidden objects.

| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/api/auth/me` | Role and effective grants of the signed-in person |
| `POST` / `PUT` | `/api/employees`, `/api/employees/{id}` | Account with `role` and `grants` (`department_id`, `knowledge_type_id`, `can_upload`). The list replaces the stored one; leave it out to keep that |
