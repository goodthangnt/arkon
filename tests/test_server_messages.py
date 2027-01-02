"""
Every message that the server sends to people has a Vietnamese translation.

Messages stay English in the code, because AI tools read them too. The portal translates
them with frontend/src/lib/i18n/vi/server.json, and notifications and audit reasons with
events.json. This test finds the messages in the source, with {0}, {1} for inserted values.

It needs the source tree and is skipped where only the backend is installed.
"""

import ast
import json
import re
from pathlib import Path

import pytest

from app.services.ai_review import regex_checks
from app.services.notification_service import NotificationType

ROOT = Path(__file__).parents[1]
FRONTEND = ROOT / "frontend" / "src"
VI = FRONTEND / "lib" / "i18n" / "vi"

pytestmark = pytest.mark.skipif(not VI.exists(), reason="needs the frontend source")

# Answered to programs only
SKIPPED_FOLDERS = {"mcp", "scripts"}

MESSAGE_FIELDS = {"progress_message", "error_message", "message", "notes", "warning", "instructions"}
EVENT_FIELDS = {"subject", "body"}
EVENT_VARIABLES = {"subject_text", "body_text"}

# The subject of a collected email; emails stay English
EMAIL_ONLY = {"Arkon — {0} new notifications"}

# Calls with a message as second argument
RESULTS = {"CheckResult", "Usability", "_fail_embedding_job"}

# Functions that return a message
MESSAGE_FUNCTIONS = {"validate_zip_content", "describe_failure", "describe_stop", "_explain", "interrupted"}

# Not shown to people, by the reason
NOT_SHOWN = {
    "MINIO_CHAT_BUCKET must be another bucket than MINIO_BUCKET",  # stops the start
    # OAuth protocol codes, read by the client program
    "redirect_uris required", "invalid_redirect_uri", "unsupported_response_type",
    "unsupported_code_challenge_method", "invalid_client", "unsupported_grant_type", "invalid_grant",
    # Only in the log of the worker
    "Disk buffer file not found: {0}",
    # The missing key of an incomplete setting, not a sentence
    "model_id",
}


def template(node):
    """The text of a string expression with {0}, {1} for values, or None."""
    parts = _parts(node)
    if parts is None:
        return None
    count, out = 0, ""
    for part in parts:
        if part is None:
            out += "{%d}" % count
            count += 1
        else:
            out += part
    return out


def _parts(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if isinstance(node, ast.JoinedStr):
        return [v.value if isinstance(v, ast.Constant) else None for v in node.values]
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _parts(node.left), _parts(node.right)
        if left is None and right is None:
            return None
        return (left or [None]) + (right or [None])
    return None


def templates(node, names):
    """All texts an expression can have, and the expressions that cannot be followed.

    `names` maps the variables in reach to the expressions assigned to them.
    """
    if isinstance(node, ast.IfExp):
        pairs = [templates(node.body, names), templates(node.orelse, names)]
    elif isinstance(node, ast.BoolOp):
        pairs = [templates(value, names) for value in node.values]
    elif isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Slice):
        pairs = [templates(node.value, names)]
    elif isinstance(node, ast.Name) and node.id in names:
        rest = {k: v for k, v in names.items() if k != node.id}
        pairs = [templates(value, rest) for value in names[node.id]]
    elif isinstance(node, ast.Constant) and not isinstance(node.value, str):
        return set(), []
    else:
        text = template(node)
        return ({text}, []) if text is not None else (set(), [node])
    return set().union(*(p[0] for p in pairs)), [n for p in pairs for n in p[1]]


def _name(node):
    return node.attr if isinstance(node, ast.Attribute) else getattr(node, "id", "")


class Messages(ast.NodeVisitor):
    def __init__(self, path, root=ROOT):
        self.path = path.relative_to(root)
        self.found, self.events, self.reasons, self.audited, self.opaque = {}, {}, {}, {}, []
        tree = ast.parse(path.read_text(encoding="utf-8"))
        self.names = self._assigned(tree.body)
        self.function = ""
        self.visit(tree)

    @staticmethod
    def _assigned(nodes):
        names = {}
        for node in nodes:
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        names.setdefault(target.id, []).append(node.value)
        return names

    def visit_FunctionDef(self, node):
        outer = self.names, self.function
        self.names = {**self.names, **self._assigned(ast.walk(node))}
        self.function = node.name
        self.generic_visit(node)
        self.names, self.function = outer

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_Return(self, node):
        if self.function in MESSAGE_FUNCTIONS and node.value is not None:
            self.add(node.value, self.found)
        self.generic_visit(node)

    def add(self, node, into):
        texts, opaque = templates(node, self.names)
        for text in texts:
            # A template without words, such as "{0}: {1}", has nothing to translate
            if re.search(r"[^\W\d_]", re.sub(r"\{\d+\}", "", text)):
                into.setdefault(text, f"{self.path}:{node.lineno}")
        self.opaque += [(str(self.path), ast.unparse(n), n.lineno) for n in opaque]

    def visit_Raise(self, node):
        call = node.exc
        if isinstance(call, ast.Call):
            is_http = _name(call.func) == "HTTPException"
            detail = [k.value for k in call.keywords if k.arg == "detail"]
            detail += call.args[1:2] if is_http else call.args[:1]
            for value in detail:
                # {"message": …, …} is found by visit_Dict
                if not isinstance(value, ast.Dict):
                    self.add(value, self.found)
        self.generic_visit(node)

    def visit_Call(self, node):
        name = _name(node.func)
        if name == "__init__" and isinstance(node.func.value, ast.Call) and node.args:
            self.add(node.args[0], self.found)
        elif name in RESULTS and len(node.args) > 1:
            self.add(node.args[1], self.found)
        elif name == "update" and _name(getattr(node.func, "value", None)) == "tracker" and len(node.args) > 1:
            self.add(node.args[1], self.found)
        elif name == "log_audit":
            action, resource = (template(a) for a in node.args[2:4])
            where = f"{self.path}:{node.lineno}"
            self.audited[(action, resource)] = where
            for keyword in node.keywords:
                if keyword.arg == "reason":
                    self.add(keyword.value, self.reasons.setdefault((action, resource), {}))
        for keyword in node.keywords:
            if keyword.arg in MESSAGE_FIELDS:
                self.add(keyword.value, self.found)
            elif keyword.arg in EVENT_FIELDS:
                self.add(keyword.value, self.events)
        self.generic_visit(node)

    def visit_Assign(self, node):
        for target in node.targets:
            if isinstance(target, ast.Attribute) and target.attr in MESSAGE_FIELDS:
                self.add(node.value, self.found)
            elif isinstance(target, ast.Name) and target.id in EVENT_VARIABLES:
                self.add(node.value, self.events)
        self.generic_visit(node)

    def visit_Dict(self, node):
        for key, value in zip(node.keys, node.values):
            if isinstance(key, ast.Constant) and key.value in MESSAGE_FIELDS:
                self.add(value, self.found)
            elif isinstance(key, ast.Constant) and key.value in EVENT_FIELDS:
                self.add(value, self.events)
        self.generic_visit(node)


def _sources():
    app = ROOT / "app"
    return [
        Messages(p) for p in sorted(app.rglob("*.py"))
        if p.relative_to(app).parts[0] not in SKIPPED_FOLDERS
    ]


# Expressions that are messages already, or text that people or the AI wrote
PASSED_ON = {
    "app/ai/mrp/writer.py": {"claim.get('subject', '')"},  # part of a prompt
    "app/ai/router_models.py": {"describe_failure(exc, api_key)"},
    "app/ai/connection_check.py": {"describe_failure(exc, api_key)"},
    "app/routers/admin_embeddings.py": {"spec.notes", "job.error_message", "result.message"},
    "app/routers/admin_models.py": {"s.notes", "result.message"},
    "app/routers/admin_omniroute.py": {"r.message"},
    "app/routers/admin_chat_models.py": {"result.message"},
    "app/services/chat/styles.py": {"str(exc)"},  # of its own StyleNotUsable
    "app/routers/admin_settings.py": {"result.message"},
    "app/routers/notifications.py": {"n.subject", "n.body"},
    "app/routers/rbac.py": {"dept.name", "emp.email"},
    "app/routers/skill_contributions.py": {"str(e)"},
    "app/routers/sources.py": {
        "source.error_message", "source.progress_message", "source.title", "title", "file.filename", "body.note",
        "subject", "body", "body.reason.strip()",
    },
    "app/routers/wiki.py": {"str(e)", "page.title"},
    "app/routers/wiki_drafts.py": {"str(e)"},
    "app/services/ai_review/llm_checks.py": {"str(parsed.get('notes') or '')"},
    "app/services/ai_review/runner.py": {"self.message"},
    "app/services/chat/files.py": {"TOO_MUCH"},
    "app/services/chat/answer.py": {
        "store.message_out(message)", "str(exc)", "describe_failure(exc, detail_allowed=False)",
    },
    "app/services/contribution_service.py": {"note.strip()", "author_note", "reason"},
    "app/services/kb_service.py": {"safe_error(e)"},
    "app/services/notification_dispatch.py": {
        "_build_email_body(emp.name or emp.email, items)", "n.subject", "n.body", "items[0].subject",
    },
    "app/services/notification_service.py": {
        "item.get('subject', '')", "item.get('body', '')", "subject", "body",
    },
    "app/services/omniroute_service.py": {"str(exc)"},
    "app/services/skill_service.py": {
        "await SkillService.validate_zip_content(file_data, name)",
        "await SkillService.validate_zip_content(file_data, zip_name)", "str(e)",
    },
    # The slug and version of a conflict error, which builds its message itself
    "app/services/wiki_service.py": {
        "page.version", "(overrides.get('final_slug') or meta.get('slug') or '').strip()",
    },
    "app/utils/progress.py": {"message"},
    "app/worker.py": {"safe_error(e)", "src.error_message", "message"},
}
PROVIDERS = "app/ai/providers/"  # super().__init__(config) of a provider is not an error text

# Standard answers of the web framework
FRAMEWORK = {"Not Found", "Method Not Allowed", "Internal Server Error", "Field required"}

# Actions on a contribution are logged for the kind of contribution
ARTIFACTS = ("wiki_draft", "skill_contribution")


@pytest.fixture(scope="module")
def sources():
    return _sources()


def _load(name):
    return json.loads((VI / f"{name}.json").read_text(encoding="utf-8"))


def _holes(text):
    return sorted(set(re.findall(r"\{\d+\}", text)))


def _portal_messages():
    """Texts marked with serverMsg("...") or serverMsg(`...`) in the portal."""
    found = set()
    for path in FRONTEND.rglob("*.ts"):
        code = path.read_text(encoding="utf-8")
        found.update(re.findall(r'serverMsg\(\s*"([^"]+)"', code))
        for text in re.findall(r"serverMsg\(\s*`([^`]+)`", code):
            numbers = iter(range(99))
            found.add(re.sub(r"\$\{[^}]*\}", lambda _: "{%d}" % next(numbers), text))
    return found


def test_every_message_is_translated(sources):
    found = {text: where for s in sources for text, where in s.found.items()}
    assert len(found) > 250, "message discovery is broken"
    translated = set(_load("server"))
    portal = _portal_messages()
    assert portal
    missing = {t: w for t, w in found.items() if t not in translated | NOT_SHOWN}
    missing.update((t, "frontend") for t in portal - translated)
    assert not missing, "add these to server.json"

    labels = {label.lower() for _, label, _ in regex_checks._PATTERNS}
    assert labels <= translated
    unused = translated - set(found) - portal - labels - FRAMEWORK
    assert not unused, "remove these from server.json"


def test_every_expression_can_be_followed(sources):
    unknown = [
        f"{path}:{line} {text}" for s in sources for path, text, line in s.opaque
        if text not in PASSED_ON.get(path, ()) and not (path.startswith(PROVIDERS) and text == "config")
    ]
    assert not unknown, "write the message as a literal, or explain it in PASSED_ON"


def test_events_are_translated(sources):
    known = _load("events")
    translated = {t for event in known["notification"].values() for field in event.values() for t in field}
    found = {text for s in sources for text in s.events}
    assert found - translated == EMAIL_ONLY
    assert translated <= found
    types = {value for name, value in vars(NotificationType).items() if name.isupper()}
    assert set(known["notification"]) == types

    reasons = {}
    for source in sources:
        for (action, resource), texts in source.reasons.items():
            for name in [resource] if resource else ARTIFACTS:
                reasons.setdefault(f"{action}:{name}", set()).update(texts)
    assert {k: v for k, v in reasons.items() if v} == {k: set(v["reason"]) for k, v in known["audit"].items()}


def test_audited_values_have_names(sources):
    labels = _load("labels")
    for source in sources:
        for (action, resource), where in source.audited.items():
            assert action in labels["auditAction"], where
            for name in [resource] if resource else ARTIFACTS:
                assert name in labels["auditResource"], where


def test_placeholders_match():
    def pairs(node):
        for key, value in node.items():
            if isinstance(value, dict):
                yield from pairs(value)
            else:
                yield key, value

    for name in ("server", "events"):
        for english, vietnamese in pairs(_load(name)):
            assert vietnamese.strip() and _holes(english) == _holes(vietnamese), english


def test_wrappers_exist():
    code = (FRONTEND / "lib" / "i18n" / "core.ts").read_text(encoding="utf-8")
    block = code.split("WRAPPERS: ReadonlySet<string> = new Set([")[1].split("]);")[0]
    wrappers = set(re.findall(r'"([^"]+)"', block))
    assert len(wrappers) > 5 and wrappers <= set(_load("server"))


SAMPLE = """
LIMIT = "Module text"
def f(a, b):
    raise HTTPException(400, f"One {a} of {b}")
    raise HTTPException(status_code=400, detail="Two " "parts" + f" and {a}")
    raise HTTPException(400, LIMIT)
    text = "First" if a else "Second"
    source.progress_message = text[:200]
    raise ValueError(a or "Third")
    return {"message": "Fourth", "subject": "Event"}
    raise HTTPException(400, build(a))
class E(Exception):
    def __init__(self):
        super().__init__("Fifth")
def describe_failure():
    return CheckResult("ok", "Sixth") if ok else "Seventh"
"""


def test_finds_messages_in_all_forms(tmp_path):
    path = tmp_path / "sample.py"
    path.write_text(SAMPLE)
    messages = Messages(path, tmp_path)
    assert set(messages.found) == {
        "One {0} of {1}", "Two parts and {0}", "Module text", "First", "Second", "Third", "Fourth", "Fifth",
        "Sixth", "Seventh",
    }
    assert set(messages.events) == {"Event"}
    assert {text for _, text, _ in messages.opaque} == {"a", "build(a)", "CheckResult('ok', 'Sixth')"}
