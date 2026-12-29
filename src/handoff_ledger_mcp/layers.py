"""Local operator notes backed by the existing project memory event log."""
from __future__ import annotations

from contextlib import closing, contextmanager
import json
from pathlib import PurePosixPath
import sqlite3
import uuid

from .exchange import validated
from .integrity import task_scope
from .memory_flow import MemoryFlow, _writer_lock
from .paths import is_link, safe_subdir
from .recall import _groups, _terms
from .memory_flow import memory_topic

LAYERS = {"long": "project", "short": "task:", "folder": "folder:"}
OWNER = "board-user"


def _folder(ex, name):
    name = name.replace("\\", "/")
    path = PurePosixPath(name)
    if (not path.parts or str(path) != name or path.is_absolute() or ":" in name
            or any(part.startswith(".") for part in path.parts)):
        raise ValueError("invalid project folder")
    current = ex.project
    for part in path.parts:
        current = current / part
        if is_link(current) or not current.is_dir():
            raise ValueError("not a project folder")
    return validated(name, 180)


def _scope(ex, layer, target):
    if layer == "long":
        return "project"
    if layer == "short":
        with ex.connect() as db:
            if not db.execute("SELECT 1 FROM task_handoffs WHERE task_id=?", (target,)).fetchone():
                raise ValueError("select a current handoff")
        return task_scope(target)
    if layer == "folder":
        return "folder:" + _folder(ex, target)
    raise ValueError("unknown layer")


def _exists(ex):
    return (safe_subdir(ex.project, ex.memory_dir_name) / "events").is_dir()


@contextmanager
def _index(ex):
    store = MemoryFlow(ex.project, memory_dir=ex.memory_dir_name)
    with _writer_lock(store):
        store._index()
        with closing(sqlite3.connect(store.index_path.as_uri() + "?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            yield store, db


def save(ex, obj):
    """Only UI-created preferences can be edited. Decisions keep their grant flow."""
    if not isinstance(obj, dict) or obj.get("layer") not in tuple(LAYERS):
        raise ValueError("invalid layer")
    scope = _scope(ex, obj["layer"], obj.get("target", ""))
    title = validated(obj["title"], 100).strip()
    body = validated(obj["body"], 2000).strip()
    key = obj.get("id")
    if type(obj.get("share")) is not bool or key is not None and not isinstance(key, str):
        raise ValueError("invalid note")
    with _index(ex) as (store, db):
        if key:
            old = db.execute("SELECT * FROM entries WHERE entry_id=?", (key,)).fetchone()
            if (not old or old["seq"] != obj.get("seq") or old["stage"] != "active"
                    or old["scope"] != scope or old["kind"] != "preference"
                    or old["actor"] != OWNER or not json.loads(old["payload_json"]).get("operator_note")):
                raise ValueError("stale or protected entry")
        else:
            key = uuid.uuid4().hex
        body = dict(title=title, body=body, scope=scope, operator_note=True, use_for_code=obj["share"])
        event = store._append_raw(actor=OWNER, event_type="import", kind="preference",
                                  payload=body, entry_id=key, scope=scope)
        if not scope.startswith("task:") and not obj.get("id"):
            event = store._append_raw(actor=OWNER, event_type="pin", kind="preference",
                                      payload={}, entry_id=key, scope=scope)
    return dict(id=key, seq=event["seq"])


def _rows(ex, layer, offset):
    if not _exists(ex):
        return []
    condition = {"long": "scope='project'", "short": "scope LIKE 'task:%'",
                 "folder": "scope LIKE 'folder:%'"}[layer]
    rows = []
    with _index(ex) as (_, db):
        sql = ("SELECT entry_id,scope,kind,stage,actor,seq,substr(title,1,100) title,"
               "substr(body,1,2000) body,json_extract(payload_json,'$.operator_note') own,"
               "json_extract(payload_json,'$.use_for_code') shared FROM entries "
               "WHERE stage='active' AND " + condition + " ORDER BY seq DESC LIMIT 31 OFFSET ?")
        for row in db.execute(sql, (offset,)):
            editable = row["actor"] == OWNER and row["kind"] == "preference" and bool(row["own"])
            try:
                title = validated(row["title"] or "—", 100)
                body = validated(row["body"] or "—", 2000)
            except ValueError:
                continue
            rows.append(dict(id=row["entry_id"], seq=row["seq"], title=title, body=body,
                             target=row["scope"].partition(":")[2], share=bool(row["shared"]) and editable,
                             editable=editable, kind=row["kind"]))
    return rows


def _settings(ex):
    with ex.connect() as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='code_layers'").fetchone():
            return {}
        return {r[0]: bool(r[1]) for r in db.execute("SELECT layer,enabled FROM code_layers")}


def configure(ex, obj):
    layer, enabled = obj["layer"], obj["enabled"]
    if layer not in LAYERS or type(enabled) is not bool:
        raise ValueError("invalid setting")
    with ex.connect() as db:
        db.execute("CREATE TABLE IF NOT EXISTS code_layers(layer TEXT PRIMARY KEY, enabled INTEGER)")
        db.execute("INSERT OR REPLACE INTO code_layers VALUES (?,?)", (layer, int(enabled)))
    return dict(enabled=enabled)


def view(ex, layer, offset=0):
    if layer not in LAYERS or not 0 <= offset <= 1000000:
        raise ValueError("invalid layer")
    rows = _rows(ex, layer, offset)
    with ex.connect() as db:
        tasks = []
        if layer == "short":
            for t in db.execute("SELECT task_id,revision,substr(summary,1,240) FROM task_handoffs "
                                "ORDER BY rowid DESC LIMIT 60"):
                try:
                    progress = validated(t[2], 240) if t[0].startswith("code-") else ""
                except ValueError:
                    progress = ""
                tasks.append(dict(id=t[0], revision=t[1], progress=progress))
        usage = []
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='code_recall'").fetchone():
            usage = [dict(topic=t[0], titles=json.loads(t[1])) for t in db.execute(
                "SELECT topic,titles FROM code_recall ORDER BY rowid DESC LIMIT 3")]
    return dict(rows=rows[:30], more=len(rows)>30, tasks=tasks, usage=usage,
                enabled=_settings(ex).get(layer, True))


def context(ex, topic, goal, names, disabled=False):
    """Only explicitly shared, active notes may leave the local board."""
    if disabled or not _exists(ex):
        return []
    scopes = {"project", task_scope(topic)}
    for name in names:
        scopes.update("folder:" + str(folder) for folder in PurePosixPath(name).parents if folder.parts)
    terms = _terms(goal + " " + " ".join(names))
    settings = _settings(ex)
    choices = {name: [] for name in LAYERS}
    with _index(ex) as (_, db):
        sql = ("SELECT scope,seq,kind,title,body FROM entries "
               "WHERE stage='active' AND kind='preference' AND actor=? AND "
               "json_extract(payload_json,'$.operator_note')=1 AND json_extract(payload_json,'$.use_for_code')=1 "
               "AND scope IN (" + ",".join("?" for _ in scopes) + ") ORDER BY seq DESC")
        unique, conflicts = _groups(db.execute(sql, (OWNER, *scopes)), separate_scopes=True)
        for row in unique:
            # Keep conflicting preferences out of unattended prompts until resolved.
            if (row["scope"], memory_topic(row["title"])) in conflicts:
                continue
            scope = row["scope"]
            title, body = row["title"], row["body"]
            try:
                validated(title, 100)
                validated(body, 2000)
            except ValueError:
                continue
            match = len(terms & _terms(title + " " + body))
            if scope == "project" and not match:
                continue
            layer = "long" if scope == "project" else "short" if scope.startswith("task:") else "folder"
            score = (layer == "short", layer == "folder", match, scope.count("/"), row["seq"])
            if settings.get(layer, True):
                choices[layer].append((score, dict(layer=layer, title=title, body=body)))
                choices[layer].sort(key=lambda pair: pair[0], reverse=True)
                del choices[layer][2:]
    result = []
    remaining = 2000
    for i in (0, 1):
        for layer in ("short", "folder", "long"):
            if len(choices[layer]) <= i or len(result) >= 4:
                continue
            item = choices[layer][i][1]
            if len(item["body"]) <= remaining:
                result.append(item)
                remaining -= len(item["body"])
    with ex.connect() as db:
        db.execute("CREATE TABLE IF NOT EXISTS code_recall(topic TEXT PRIMARY KEY, titles TEXT)")
        db.execute("INSERT OR REPLACE INTO code_recall VALUES (?,?)",
                   (topic, json.dumps([r["title"] for r in result], ensure_ascii=False)))
        db.execute("DELETE FROM code_recall WHERE rowid NOT IN (SELECT rowid FROM code_recall ORDER BY rowid DESC LIMIT 30)")
    return result
