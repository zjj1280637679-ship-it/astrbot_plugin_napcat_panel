"""Message and attachment archives. One SQLite database and blob namespace per scope."""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import sqlite3
import tempfile
import time
from contextlib import closing, contextmanager
from pathlib import Path
from threading import Lock

from .faults import Fault

_SCHEMA = """
CREATE TABLE IF NOT EXISTS messages(
    seq INTEGER PRIMARY KEY, id TEXT UNIQUE NOT NULL, mid TEXT UNIQUE NOT NULL,
    ts INTEGER NOT NULL, sender TEXT NOT NULL, nick TEXT NOT NULL,
    text TEXT NOT NULL, reply TEXT NOT NULL, notes TEXT NOT NULL DEFAULT '{}');
CREATE INDEX IF NOT EXISTS chronology ON messages(ts, seq);
CREATE INDEX IF NOT EXISTS by_sender ON messages(sender, ts, seq);
CREATE TABLE IF NOT EXISTS attachments(
    id TEXT PRIMARY KEY, parent INTEGER NOT NULL REFERENCES messages(seq) ON DELETE CASCADE,
    pos INTEGER NOT NULL, kind TEXT NOT NULL, name TEXT NOT NULL,
    blob TEXT, original TEXT, size INTEGER NOT NULL DEFAULT 0, cached_at INTEGER,
    notes TEXT NOT NULL DEFAULT '{}', UNIQUE(parent,pos));
CREATE INDEX IF NOT EXISTS by_blob ON attachments(blob);
CREATE TABLE IF NOT EXISTS qq_seq(
    parent INTEGER PRIMARY KEY REFERENCES messages(seq) ON DELETE CASCADE,
    real_seq TEXT NOT NULL UNIQUE, msg_id TEXT, positions TEXT);
CREATE TABLE IF NOT EXISTS qq_origin(
    attachment TEXT PRIMARY KEY REFERENCES attachments(id) ON DELETE CASCADE,
    size INTEGER NOT NULL, md5 TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS cache_pending(
    attachment TEXT PRIMARY KEY REFERENCES attachments(id) ON DELETE CASCADE,
    scope TEXT NOT NULL, route TEXT NOT NULL, created INTEGER NOT NULL,
    due REAL NOT NULL, expires REAL NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
    reason TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS due_cache ON cache_pending(due);
CREATE TABLE IF NOT EXISTS forgotten(digest TEXT PRIMARY KEY) WITHOUT ROWID;
"""
_KINDS = ("image", "video", "record", "file")

# QQ pages can arrive in reverse order. Pad the decimal sequence to compare even
# 20-digit values without overflowing SQLite integers. Local seq breaks any ties.
_TIMELINE = "messages m LEFT JOIN qq_seq q ON q.parent=m.seq"
_RANK = "printf('%20s', coalesce(q.real_seq, m.seq))"


def _name(item):
    # Only retain a label. No signed URL, absolute path or transport metadata.
    raw = str(item.get("name") or "").strip()
    if "://" in raw or raw.lower().startswith(("base64:", "data:")):
        return item["kind"]
    leaf = re.split(r"[/\\]", re.split(r"[?#]", raw)[0])[-1].strip(". ")
    return re.sub(r'[\x00-\x1f<>:"|*]', "_", leaf)[:255] or item["kind"]


def _object_folder(folder):
    """Long Windows names only for local blob I/O, never SQLite or URI lookups."""
    if os.name == "nt" and len(str(folder).encode("utf-16-le")) // 2 + 65 >= 260:
        if (not re.fullmatch(r"[a-zA-Z]:", folder.drive)
                or not re.fullmatch(r"[a-f0-9]{64}", folder.name)
                or folder.resolve(strict=True) != folder):
            raise Fault("invalid_archive_path", "档案路径异常。")
        return Path("\\\\?\\" + str(folder))
    return folder


def _digest(folder, data):
    # Salt per scope. Equal bytes in separate groups cannot be linked by filename.
    h = hashlib.sha256(bytes.fromhex(folder.name))
    if isinstance(data, Path):
        with data.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                h.update(chunk)
    else:
        h.update(data)
    return h.hexdigest()


def _one(db, sql, args):
    row = db.execute(sql, args).fetchone()
    if row is None:
        raise LookupError("当前会话没有这条记录。")
    return row


def _anchor(db, ident):
    return _one(db, """SELECT ts,seq FROM messages WHERE id=? OR
                     seq=(SELECT parent FROM attachments WHERE id=?)""", (ident, ident))


def _attachment(row, mid, sender):
    return dict(id=row["id"], mid=mid, sender=sender, index=row["pos"], kind=row["kind"],
                name=row["name"], saved=bool(row["blob"]), size=row["size"],
                cached=row["cached_at"] is not None, notes=json.loads(row["notes"]))


def _message(db, row):
    item = dict(row)
    seq = item.pop("seq")
    item["notes"] = json.loads(item["notes"])
    rows = db.execute("SELECT * FROM attachments WHERE parent=? ORDER BY pos", (seq,))
    item["attachments"] = [_attachment(a, row["mid"], row["sender"]) for a in rows]
    return item


def _info(db, ident):
    row = _one(db, """SELECT a.*,m.mid,m.sender FROM attachments a
                     JOIN messages m ON a.parent=m.seq WHERE a.id=?""", (ident,))
    return _attachment(row, row["mid"], row["sender"])


def _bind_sequence(db, parent, msg):
    """Persist only the locator. Attachment ordinals and QQ element indices differ."""
    real = msg.get("real_seq")
    if not real:
        return
    native_id = msg.get("nt_id")
    files = msg.get("attachments", [])
    kinds = [f["kind"] for f in files]
    # Remember the initial layout even after an individual attachment is forgotten.
    # Only the type and element offset survive, never a forgotten filename.
    positions = json.dumps([[f["kind"], f.get("element")] for f in files])
    old = db.execute("SELECT * FROM qq_seq WHERE parent=?", (parent,)).fetchone()
    if old and kinds != [kind for kind, _ in json.loads(old["positions"])]:
        raise Fault("attachment_layout_conflict", "同一群消息的附件数量、类型或顺序发生变化。")
    if old and bool(native_id) != bool(old["msg_id"]):
        for row in db.execute("SELECT pos,kind,name FROM attachments WHERE parent=?", (parent,)):
            if kinds.count(row["kind"]) > 1 and row["name"] != _name(files[row["pos"]]):
                raise Fault("attachment_order_unverified", "同类型附件的排列顺序无法确认。")
    if old:
        if old["real_seq"] != real or (native_id and old["msg_id"] and
                (old["msg_id"] != native_id or old["positions"] != positions)):
            raise Fault("native_reference_conflict", "同一群消息的原生编号发生变化。")
        if native_id and not old["msg_id"]:
            db.execute("UPDATE qq_seq SET msg_id=?,positions=? WHERE parent=?",
                       (native_id, positions, parent))
    else:
        db.execute("INSERT INTO qq_seq VALUES(?,?,?,?)", (parent, real, native_id, positions))
    if native_id:
        for row in db.execute("SELECT id,pos FROM attachments WHERE parent=?", (parent,)):
            file = files[row["pos"]]
            size, md5 = file.get("size", 0), file.get("md5") or ""
            prev = db.execute("SELECT * FROM qq_origin WHERE attachment=?", (row["id"],)).fetchone()
            if prev:
                if ((size and prev["size"] and size != prev["size"]) or
                        (md5 and prev["md5"] and md5 != prev["md5"])):
                    raise Fault("origin_proof_conflict", "QQ 原件校验信息已变更。")
                size, md5 = size or prev["size"], md5 or prev["md5"]
            db.execute("INSERT OR REPLACE INTO qq_origin VALUES(?,?,?)", (row["id"], size, md5))


class Store:
    def __init__(self, root: Path):
        self.root = Path(root).absolute()
        if (self.root.resolve() != self.root or self.root.drive.startswith("\\\\")
                or self.root.is_symlink() or self.root.is_junction()):
            raise Fault("invalid_archive_path", "档案路径异常。")
        self._opened = set()
        self._lock = Lock()
        self._room_locks = {}

    @staticmethod
    def _collect(db, folder, names):
        # Only after the metadata deletion has committed. Recheck each reference
        # under the write lock in case another process saved the same data.
        db.execute("BEGIN IMMEDIATE")
        for name in names:
            if not re.fullmatch(r"[0-9a-f]{64}|pending-[\w-]+\.part", name):
                continue
            if not db.execute("SELECT 1 FROM attachments WHERE blob=?", (name,)).fetchone():
                try:
                    (_object_folder(folder) / name).unlink(missing_ok=True)
                except PermissionError:
                    pass  # Windows may still have an open reader. Retry on reopen.
        db.commit()

    @contextmanager
    def _db(self, scope, write=False):
        if not isinstance(scope, str) or not scope.strip():
            raise Fault("invalid_archive_scope", "需要会话范围。")
        folder = self.root / hashlib.sha256(scope.encode()).hexdigest()
        if self.root.is_symlink() or self.root.is_junction():
            raise Fault("invalid_archive_path", "档案路径异常。")
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / "archive.sqlite3"
        if folder.is_symlink() or folder.is_junction() or path.is_symlink():
            raise Fault("invalid_archive_path", "档案路径异常。")
        # Queue inside each room instead of having SQLite busy-wait on itself.
        # No cross-room lock during a transaction or a file write.
        with self._lock:
            lane = self._room_locks.setdefault(folder, Lock())
        with lane, closing(sqlite3.connect(path, timeout=10, isolation_level=None)) as db:
            if write:
                # Keep the rollback journal file empty between commits. No
                # synchronous=OFF/NORMAL, and no WAL checkpoints on shutdown.
                db.execute("PRAGMA journal_mode=TRUNCATE").fetchone()
                db.execute("PRAGMA synchronous=FULL")
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            if folder not in self._opened:
                db.executescript(_SCHEMA)
                db.execute("BEGIN IMMEDIATE")
                columns = {r["name"] for r in db.execute("PRAGMA table_info(attachments)")}
                if "original" not in columns:
                    db.execute("ALTER TABLE attachments ADD COLUMN original TEXT")
                    db.execute("UPDATE attachments SET original=blob")
                if "size" not in columns:
                    db.execute("ALTER TABLE attachments ADD COLUMN size INTEGER NOT NULL DEFAULT 0")
                if "cached_at" not in columns:
                    db.execute("ALTER TABLE attachments ADD COLUMN cached_at INTEGER")
                db.commit()
                self._collect(db, folder, (p.name for p in folder.iterdir()))
                self._opened.add(folder)
            with db:
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                yield db, folder

    def ingest(self, scope, msg, *, pending=None, allowed=None):
        mid = str(msg.get("mid") or "").strip()
        if not mid:
            raise Fault("missing_message_id", "缺少平台消息号。")
        with self._db(scope, True) as (db, folder):
            # Recheck under the same write lock as dismiss. A revoked writer
            # arriving behind the cancellation cannot reinsert its old intent.
            if allowed is not None and not allowed():
                raise LookupError("已撤回归档")
            real = msg.get("real_seq")
            alias = f"nt:{real}" if real else mid
            if db.execute("SELECT 1 FROM forgotten WHERE digest IN (?,?)",
                          (_digest(folder, mid.encode()), _digest(folder, alias.encode()))).fetchone():
                raise LookupError("这条记录已删除。")
            old = db.execute("SELECT * FROM messages WHERE mid=?", (mid,)).fetchone()
            if real:
                other = db.execute("""SELECT m.* FROM messages m JOIN qq_seq q
                                      ON q.parent=m.seq WHERE q.real_seq=?""", (real,)).fetchone()
                if old and other and old["seq"] != other["seq"]:
                    raise Fault("message_identity_conflict", "平台消息和原生消息不一致。")
                old = old or other
            if old:
                if old["sender"] != str(msg.get("sender") or ""):
                    raise Fault("message_sender_conflict", "相同消息编号的发送者不一致。")
                if real and old["ts"] != int(msg["ts"]):
                    raise Fault("message_time_conflict", "相同群序号的发送时间不一致。")
                _bind_sequence(db, old["seq"], msg)
                if real and old["mid"] == alias and mid != alias:
                    db.execute("UPDATE messages SET mid=? WHERE seq=?", (mid, old["seq"]))
                    old = _one(db, "SELECT * FROM messages WHERE mid=?", (mid,))
                return _message(db, old)
            ident = "m_" + secrets.token_hex(10)
            values = [str(msg.get(k) or "") for k in ("sender", "nick", "text", "reply")]
            seq = db.execute(
                "INSERT INTO messages(id,mid,ts,sender,nick,text,reply) VALUES(?,?,?,?,?,?,?)",
                (ident, mid, int(msg["ts"]), *values),
            ).lastrowid
            for i, item in enumerate(msg.get("attachments") or ()):
                if item.get("kind") not in _KINDS:
                    raise Fault("unknown_attachment_kind", "无法识别附件类型。")
                db.execute("INSERT INTO attachments(id,parent,pos,kind,name) VALUES(?,?,?,?,?)",
                           ("a_" + secrets.token_hex(10), seq, i, item["kind"], _name(item)))
            _bind_sequence(db, seq, msg)
            result = _message(db, _one(db, "SELECT * FROM messages WHERE seq=?", (seq,)))
            # Only the live arrival path creates work. Neither redelivery, search,
            # history import nor opening an old database can backfill an archive.
            if pending is not None:
                route, want = pending
                ids = [a["id"] for a in result["attachments"] if want(a)]
                stamp = time.time()
                db.executemany("""INSERT INTO cache_pending
                    (attachment,scope,route,created,due,expires) VALUES(?,?,?,?,?,?)""",
                    ((aid, scope, route, int(stamp), stamp, stamp + 3600) for aid in ids))
                result["_queued"] = ids
            return result

    def pending_scopes(self):
        """Discover only existing queues. Never open a legacy archive for writing."""
        scopes = {}
        unreadable = 0
        if not self.root.exists():
            return scopes, unreadable
        for folder in self.root.iterdir():
            if not re.fullmatch(r"[a-f0-9]{64}", folder.name):
                continue
            path = folder / "archive.sqlite3"
            try:
                if (path.resolve(strict=True) != path or not path.is_file()
                        or path.stat().st_nlink != 1):
                    raise ValueError
                with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.3)) as db:
                    db.execute("PRAGMA trusted_schema=OFF")
                    if not db.execute("""SELECT 1 FROM sqlite_master
                                      WHERE type='table' AND name='cache_pending'""").fetchone():
                        continue
                    row = db.execute("SELECT scope,COUNT(*) FROM cache_pending GROUP BY scope").fetchall()
                    if not row:
                        continue
                    scope, count = row[0]
                    if (len(row) != 1 or not isinstance(scope, str)
                            or hashlib.sha256(scope.encode()).hexdigest() != folder.name):
                        raise ValueError
                    scopes[scope] = count
            except (OSError, RuntimeError, ValueError, sqlite3.Error):
                unreadable += 1
        return scopes, unreadable

    def next_pending(self, scope):
        with self._db(scope) as (db, _):
            row = db.execute("""SELECT p.*, a.*, m.ts, m.mid, m.sender, q.real_seq
                                FROM cache_pending p JOIN attachments a ON a.id=p.attachment
                                JOIN messages m ON m.seq=a.parent
                                LEFT JOIN qq_seq q ON q.parent=a.parent
                                ORDER BY p.due,p.rowid LIMIT 1""").fetchone()
            if not row:
                return None
            if row["scope"] != scope:
                raise ValueError("待办与会话不匹配")
            info = _attachment(row, row["mid"], row["sender"])
            info.update(ts=row["ts"], real_seq=row["real_seq"])
            return info, {k: row[k] for k in ("route", "expires", "due", "attempts", "reason")}

    def defer(self, scope, ident, due, attempts, reason):
        with self._db(scope, True) as (db, _):
            db.execute("""UPDATE cache_pending SET due=MIN(?,expires),attempts=?,reason=?
                          WHERE attachment=?""", (due, attempts, reason, ident))

    def dismiss(self, scope, ident=None):
        with self._db(scope, True) as (db, _):
            if ident is None:
                return db.execute("DELETE FROM cache_pending").rowcount
            return db.execute("DELETE FROM cache_pending WHERE attachment=?", (ident,)).rowcount

    def prune(self, scope, want):
        with self._db(scope, True) as (db, _):
            rows = db.execute("""SELECT p.attachment,a.kind,a.name FROM cache_pending p
                                 JOIN attachments a ON a.id=p.attachment""")
            disabled = [row["attachment"] for row in rows if not want(row)]
            db.executemany("DELETE FROM cache_pending WHERE attachment=?", ((a,) for a in disabled))
            return disabled

    def native_ref(self, scope, ident):
        """Resolve a trusted room-local attachment ID, never a model-supplied sequence."""
        with self._db(scope) as (db, _):
            row = db.execute("""SELECT q.real_seq,q.msg_id,q.positions,a.pos FROM attachments a
                             JOIN qq_seq q ON q.parent=a.parent WHERE a.id=? AND q.msg_id IS NOT NULL""",
                             (ident,)).fetchone()
            if row:
                return dict(seq=row["real_seq"], msg_id=row["msg_id"],
                            index=json.loads(row["positions"])[row["pos"]][1])

    def origin(self, scope, ident):
        with self._db(scope) as (db, _):
            row = db.execute("SELECT size,md5 FROM qq_origin WHERE attachment=?", (ident,)).fetchone()
            return dict(row) if row else {}

    def get_message(self, scope, id):
        with self._db(scope) as (db, _):
            return _message(db, _one(db, "SELECT * FROM messages WHERE id=?", (id,)))

    def by_mid(self, scope, mid, *, real_seq=None):
        with self._db(scope) as (db, _):
            row = _one(db, "SELECT * FROM messages WHERE mid=?", (str(mid),))
            if real_seq:
                bound = db.execute("SELECT parent,real_seq FROM qq_seq WHERE parent=? OR real_seq=?",
                                   (row["seq"], str(real_seq))).fetchone()
                if bound and (bound["parent"] != row["seq"] or bound["real_seq"] != str(real_seq)):
                    raise Fault("message_sequence_conflict", "同一 QQ 消息号对应的群序号已变化。")
            return _message(db, row)

    def source_info(self, scope, id):
        with self._db(scope) as (db, _):
            row = _one(db, """SELECT a.*,m.mid,m.ts,m.sender,q.real_seq FROM attachments a
                        JOIN messages m ON a.parent=m.seq LEFT JOIN qq_seq q ON q.parent=m.seq
                        WHERE a.id=?""", (id,))
            return dict(_attachment(row, row["mid"], row["sender"]),
                        ts=row["ts"], real_seq=row["real_seq"])

    def info(self, scope, id):
        with self._db(scope) as (db, _):
            return _info(db, id)

    def search(self, scope, *, keyword="", sender="", kind="", start=0, end=0,
               before="", limit=10, media_kind=None, order="desc", with_sequence=False,
               exclude_mid=""):
        """Inclusive Unix second bounds. Resume after the last ID in the chosen order."""
        return self._search(scope, keyword, sender, kind, start, end, order, limit, media_kind,
                            exclude_mid, before=before, with_sequence=with_sequence)["messages"]

    def search_page(self, scope, *, keyword="", sender="", kind="", start=0, end=0,
                    order="desc", limit=8, page=None, exclude_mid="", media_kind=None):
        """Count local matches and optionally read a 1-based page in the same snapshot."""
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("每页条数无效。")
        if page is not None and (type(page) is not int or page < 1):
            raise ValueError("页码从 1 开始。")
        return self._search(scope, keyword, sender, kind, start, end, order, limit, media_kind,
                            exclude_mid, count=True, page=page)

    def _search(self, scope, keyword, sender, kind, start, end, order, limit, media_kind,
                exclude_mid, *, before="", with_sequence=False, count=False, page=None):
        if order not in ("asc", "desc"):
            raise ValueError("检索顺序须为 asc 或 desc。")
        op, direction = (">", "ASC") if order == "asc" else ("<", "DESC")
        with self._db(scope) as (db, _):
            where = ["m.ts>=:start"]
            args = dict(start=int(start), end=int(end), sender=str(sender), kind=kind,
                        key=keyword, limit=min(100, max(1, int(limit))))
            if end:
                where.append("m.ts<=:end")
            if exclude_mid:
                where.append("""(m.mid<>:excluded OR EXISTS
                             (SELECT 1 FROM attachments a WHERE a.parent=m.seq))""")
                args["excluded"] = str(exclude_mid)
            if before:
                row = _one(db, f"SELECT m.ts,{_RANK} AS rank,m.seq FROM {_TIMELINE} WHERE m.id=?",
                           (before,))
                args.update(dict(row))
                where.append(f"(m.ts,{_RANK},m.seq){op}(:ts,:rank,:seq)")
            if sender:
                if str(sender).isdigit():
                    where.append("m.sender=:sender")
                else:
                    where.append("(m.sender=:sender OR instr(lower(m.nick),lower(:sender)))")
            if kind == "text":
                where.append("trim(m.text, char(9,10,11,12,13,32,12288))<>''")
            elif kind and kind != "all":
                test = "a.kind=:kind"
                if kind == "video" and media_kind:
                    # Apply the adapter's file classification *before* LIMIT and pagination.
                    db.create_function("file_kind", 1, lambda name: media_kind(
                        {"kind": "file", "name": name}), deterministic=True)
                    test += " OR (a.kind='file' AND file_kind(a.name)=:kind)"
                where.append(f"EXISTS (SELECT 1 FROM attachments a WHERE a.parent=m.seq AND ({test}))")
            if keyword:
                # Search note labels and visible values, never serialized keys or author IDs.
                needle = keyword.lower()

                def note_match(raw):
                    return any(needle in label.lower() or needle in note["value"].lower()
                               for label, note in json.loads(raw).items())

                db.create_function("note_match", 1, note_match, deterministic=True)
                where.append("""(instr(lower(m.text),lower(:key))
                    OR (m.notes<>'{}' AND note_match(m.notes))
                    OR EXISTS (SELECT 1 FROM attachments a WHERE a.parent=m.seq AND
                       (instr(lower(a.name),lower(:key)) OR (a.notes<>'{}' AND note_match(a.notes)))))""")
            predicate = " AND ".join(where)
            result = {"messages": []}
            args["offset"] = 0
            if count:
                stats = db.execute(f"""SELECT COUNT(*), MIN(m.ts), MAX(m.ts)
                                     FROM messages m WHERE {predicate}""", args).fetchone()
                total, earliest, latest = stats
                result.update(total=total, earliest=earliest, latest=latest)
                if page is None or (page - 1) * limit >= total:
                    return result
                args["offset"] = (page - 1) * limit
            # Only the internal local/QQ merge needs these tie-breakers.
            fields = "m.*,q.real_seq,m.seq AS _local_seq" if with_sequence else "m.*"
            sql = f"""SELECT {fields} FROM {_TIMELINE} WHERE {predicate}
                    ORDER BY m.ts {direction},{_RANK} {direction},m.seq {direction}
                    LIMIT :limit OFFSET :offset"""
            result["messages"] = [_message(db, row) for row in db.execute(sql, args)]
            return result

    def around(self, scope, id, radius=5, *, with_sequence=False):
        with self._db(scope) as (db, _):
            ts, seq = _anchor(db, id)
            n = min(50, max(0, int(radius)))
            base = f"SELECT m.*,q.real_seq FROM {_TIMELINE}"
            anchor = _one(db, base + " WHERE m.seq=?", (seq,))
            key = (ts, anchor["real_seq"] or seq, seq, n)

            def side(op, direction):
                return db.execute(f"""{base} WHERE (m.ts,{_RANK},m.seq) {op} (?,printf('%20s',?),?)
                                   ORDER BY m.ts {direction},{_RANK} {direction},m.seq {direction}
                                   LIMIT ?""", key).fetchall()

            rows = [*reversed(side("<", "DESC")), anchor, *side(">", "ASC")]
            result = [_message(db, row) for row in rows]
            if not with_sequence:
                for row in result:
                    row.pop("real_seq")
            return result

    def save(self, scope, id, data, *, cached=False, repair=None, pending=None):
        if not isinstance(data, bytes) or not data:
            code = "empty_content" if isinstance(data, bytes) else "invalid_content"
            raise Fault(code, "附件内容为空或类型错误。")
        with self._db(scope, True) as (db, folder):
            row = _one(db, "SELECT blob,original,cached_at FROM attachments WHERE id=?", (id,))
            if pending is not None and (not pending() or not db.execute(
                    "SELECT 1 FROM cache_pending WHERE attachment=? AND scope=?", (id, scope)).fetchone()):
                raise PermissionError("待办已失效")
            old = row["blob"]
            name = _digest(folder, data)
            if row["original"] and row["original"] != name and not (
                    repair and old == repair == row["original"] and row["cached_at"] is not None):
                raise Fault("original_conflict", "附件已有不同的原件。")
            path = _object_folder(folder) / name
            if path.is_symlink() or (path.exists() and path.stat().st_nlink != 1):
                raise Fault("invalid_original_path", "原件路径异常。")
            if not path.exists():
                fp = tempfile.NamedTemporaryFile(dir=path.parent, prefix="pending-",
                                                 suffix=".part", delete=False)
                try:
                    with fp:
                        fp.write(data)
                        fp.flush()
                        os.fsync(fp.fileno())
                    if pending is not None and not pending():
                        raise PermissionError("待办已取消")
                    os.replace(fp.name, path)
                finally:
                    Path(fp.name).unlink(missing_ok=True)
            elif _digest(folder, path) != name:
                raise Fault("stored_checksum_mismatch", "本地原件校验失败。")
            if pending is not None and not pending():
                raise PermissionError("待办已取消")
            when = (row["cached_at"] if old else time.time_ns()) if cached else None
            db.execute("UPDATE attachments SET blob=?,original=?,size=?,cached_at=? WHERE id=?",
                       (name, name, len(data), when, id))
            # A successful manual fetch, pin or automatic download settles
            # the same intent. A crash can never commit just one of the two.
            db.execute("DELETE FROM cache_pending WHERE attachment=?", (id,))
            return _info(db, id)

    def trim(self, scope, max_bytes):
        """Evict oldest cached objects, counting only bytes not pinned by any favorite."""
        limit = max(0, int(max_bytes))
        with self._db(scope, True) as (db, folder):
            rows = db.execute("""SELECT blob,MAX(size) AS bytes FROM attachments
                               WHERE blob IS NOT NULL GROUP BY blob
                               HAVING COUNT(*)=COUNT(cached_at)
                               ORDER BY MAX(cached_at),blob""").fetchall()
            size = sum(r["bytes"] for r in rows)
            released = 0
            names = []
            for row in rows:
                if size - released <= limit:
                    break
                names.append(row["blob"])
                released += row["bytes"]
            if names:
                db.executemany("""UPDATE attachments SET blob=NULL,cached_at=NULL
                                  WHERE cached_at IS NOT NULL AND blob=?""", ((n,) for n in names))
                db.commit()
                self._collect(db, folder, names)
            return {"released": released, "remaining": size - released}

    def blob(self, scope, id):
        """Private adapter access only. Never put the returned path in a tool response."""
        with self._db(scope) as (db, folder):
            name = _one(db, "SELECT blob FROM attachments WHERE id=?", (id,))["blob"]
            if not name:
                return None
            if not re.fullmatch("[0-9a-f]{64}", name):
                raise Fault("invalid_object_id", "档案编号无效。")
            path = _object_folder(folder) / name
            if path.is_symlink():
                raise Fault("invalid_original_path", "原件路径异常。")
            if not path.is_file():
                raise Fault("stored_original_unavailable", "原件丢失或校验失败。")
            if path.stat().st_nlink != 1:
                raise Fault("invalid_original_path", "原件路径异常。")
            if _digest(folder, path) != name:
                raise Fault("stored_checksum_mismatch", "本地原件校验失败。")
            return path

    def note(self, scope, id, key, value, author):
        if not isinstance(key, str) or not key.strip() or not isinstance(value, str):
            raise Fault("invalid_note", "标注需要名称和文本。")
        with self._db(scope, True) as (db, _):
            table = "attachments" if str(id).startswith("a_") else "messages"
            row = _one(db, f"SELECT notes FROM {table} WHERE id=?", (id,))
            notes = json.loads(row["notes"])
            if value == "":
                notes.pop(key, None)
            else:
                notes[key] = dict(value=value, author=str(author))
            db.execute(f"UPDATE {table} SET notes=? WHERE id=?",
                       (json.dumps(notes, ensure_ascii=False), id))
            if table == "attachments":
                return _info(db, id)
            return _message(db, _one(db, "SELECT * FROM messages WHERE id=?", (id,)))

    def forget(self, scope, id):
        with self._db(scope, True) as (db, folder):
            _, seq = _anchor(db, id)
            if str(id).startswith("a_"):
                names = db.execute("SELECT blob FROM attachments WHERE id=?", (id,)).fetchall()
                db.execute("DELETE FROM attachments WHERE id=?", (id,))
            else:
                names = db.execute("SELECT blob FROM attachments WHERE parent=?", (seq,)).fetchall()
                mid = _one(db, "SELECT mid FROM messages WHERE id=?", (id,))["mid"]
                db.execute("INSERT INTO forgotten(digest) VALUES(?)",
                           (_digest(folder, mid.encode()),))
                real = db.execute("SELECT real_seq FROM qq_seq WHERE parent=?", (seq,)).fetchone()
                if real:
                    db.execute("INSERT OR IGNORE INTO forgotten(digest) VALUES(?)",
                               (_digest(folder, ("nt:" + real["real_seq"]).encode()),))
                db.execute("DELETE FROM messages WHERE id=?", (id,))
            db.commit()
            self._collect(db, folder, (row[0] for row in names if row[0]))
            return {"id": id, "deleted": True}
