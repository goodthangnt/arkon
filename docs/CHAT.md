# Chat

The page **Ask** (`/chat`) answers questions from the documents and wiki pages that the person may see, and shows the passage behind each statement. Everybody who can sign in can use it. An administrator first adds at least one model, see [Setup](SETUP.md#4-configure-ai-providers).

## For everybody

- **Ask.** Arkon searches, reads and then writes. A number in the answer opens the passage that it is based on. An answer without a source says so; check it elsewhere.
- **Choose the model.** Each model has a label. *Internal* models run on the organization's own servers. With a *Public* model, the question, the earlier messages and the attached files leave the organization. Arkon asks once when a conversation with files changes from an internal to a public model, but it does not forbid anything: you decide what may be sent. It also asks when the model of such a conversation is no longer offered and only a public one could take its place.
- **Choose the answer style.** An organization can offer styles for its own kinds of questions, for example what an answer about prices must list. The style applies to the next questions and is shown below each answer. Without one, answers are short and general.
- **Attach files.** PDF, DOCX, XLSX, PNG, JPG and WEBP, up to 20 MB and 200 pages each, 20 files in one conversation. Scans and images are read by the chosen model. If it cannot read images, the answer names the pages that are missing. Pictures in a Word file count as further pages after its text; its headers and footers are not read. A long file is read in parts, and the answer says how much of it was read.
- **Stop.** The button ends the answer. So does closing the tab or opening another page of Arkon. What was written stays.
- **Delete.** Deleting a conversation also deletes its files, for good. Nothing is deleted on its own.

Limits for each person: one answer at a time, 30 questions in 10 minutes, 4,000 characters per question, 20 files being read, and 2 GB of files in all conversations.

## Who sees what

- Only you can open your conversations and files. Administrators cannot; they see how many answers each model gave and how they were rated.
- The rights are checked again for every search and every text that is read ([Access Control](ACCESS-CONTROL.md)).
- When you lose the right for anything that was read for an answer, or it is deleted, the answer is hidden, even if it did not cite it. Later answers do not use it either.
- Attached files never become documents. They are not in the wiki, the search or MCP.
- When files of a conversation are sent to a public model, the audit log records who did it, the model and the number of files, without names or content.

## For administrators

- The label *Internal* is your statement. Arkon cannot see where OmniRoute sends a request, so give it only to a fixed local model without a public fallback. It counts for one model at one address; after a change of the address, test the model again.
- When OmniRoute does not say how much text a model reads, saving the model tries growing sizes up to 128,000 tokens and uses one step less than the largest that worked. To use the full size, enter the context length in OmniRoute.
- **Answer styles** (Settings, “Answer styles of the chat”). A style is a skill whose `SKILL.md` goes with every question, at most 16,000 characters. Other skills are read only when a model decides to, which it rarely does for a simple question. Upload the skill on the Skills page, offer it as a style, and preselect a style and a model for each department. Only people who may see the skill can choose it. A new version applies to the next question; a version that is too long or cannot be read gives an error instead of an answer without its rules. Test a style with each model: small models often miss part of long rules.
- A question without attached files is always searched first, with the words of the model and those of the person. An answer that a model gives without a search is thrown away, because small models invent prices and deadlines. They can still be wrong: check important answers in the sources.
- When a model fails, the person gets an error. Arkon never switches to another model.
- In a conversation with files, a search can contain text of the files. It goes to the search model only when that one is marked as in-house, whichever chat model was chosen. Otherwise Arkon searches by words.
- Files are kept in the bucket `MINIO_CHAT_BUCKET` (default `arkon-chat`). It must be another bucket than `MINIO_BUCKET`, or Arkon does not start. The gateway does not serve it. The database holds the questions and answers, so **a database backup contains them**; a backup of the normal bucket does not contain the files. After a restore without that bucket, the conversations stay and their files cannot be opened.
- The skills worker reads each attached file in a process of its own with at most 2 GB of memory and 4 minutes, so a harmful file ends only itself. Up to `WORKER_MAX_JOBS` (default 3) files are read at once. Also, every night it deletes stored files without a conversation.
- A proxy in front of Arkon must not buffer answers. Arkon sends `X-Accel-Buffering: no`, which nginx follows, and a sign of life every 15 seconds, so an idle limit of one minute is enough.

## For developers

| Part | File |
|---|---|
| Endpoints and events | `app/routers/chat.py` |
| Rights, limits, stored messages | `app/services/chat/store.py` |
| One answer, from the question to the stored text | `app/services/chat/answer.py` |
| What the model can do; only reading | `app/services/chat/tools.py` |
| Attached files | `app/services/chat/files.py` |
| Reading one file, with limits | `app/services/chat/extract.py` |
| Source marks in a text that arrives in pieces | `app/services/chat/citations.py` |
| Page | `frontend/src/components/chat/` |

The answer to a question is a stream of server-sent events: `start`, `step`, `progress`, `text`, `reset` (the text so far was not the answer), `done` with the stored message.

A new tool must load the rights itself, and must give everything it returns a mark or add it to `Toolbox.used`. Otherwise an answer stays visible after the right for its source is gone. `tests/access/test_chat.py` lets a model ask for everything and looks for hidden names.
