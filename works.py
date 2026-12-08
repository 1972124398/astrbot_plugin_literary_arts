"""The sketchbook lives under AstrBot's plugin data directory."""

import json
import sqlite3
from contextlib import closing
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from urllib.parse import unquote

# Rows from releases before delivery tracking are treated as already shared.
VISIBLE = "(owner = ? OR COALESCE(json_extract(content, '$.delivered'), 1) = 1)"


def conversation_key(origin: str) -> str:
    parts = origin.split(":", 2)
    if len(parts) == 3 and parts[1] == "GroupMessage":
        session = parts[2].split("|")
        group = (
            unquote(session[2])
            if len(session) in (3, 4) and session[1] == "group"
            else parts[2]
        )
        return parts[0] + ":group:" + group
    return origin


@dataclass
class Work:
    id: str
    kind: str
    title: str
    body: str
    aside: str = ""
    summary: str = ""
    brief: str = ""
    parent: str = ""
    chapter: int = 0
    asset: str = ""
    medium: str = ""
    delivery_mode: str = "requested"
    delivered: bool = True
    direction: dict = field(default_factory=dict)
    theme: str = ""
    profile: dict = field(default_factory=dict)
    visual: dict = field(default_factory=dict)
    reference_id: str = ""
    chapter_title: str = ""

    def continuity(self) -> dict:
        return self.title_context() | {
            "设定与前情": self.summary,
            "最近的正文或原稿": self.body,
            "创作方案": self.direction,
            "角色设定": self.profile,
            "成图识别": self.visual,
        }

    def title_context(self) -> dict:
        return {
            "编号": self.id,
            "标题": self.title,
            "章数": self.chapter,
            "类型": self.kind,
            **({"状态": "待重发"} if not self.delivered else {}),
        }


class Sketchbook:
    def __init__(self, root: Path):
        self.root = root
        self.files = root / "works"
        self.files.mkdir(parents=True, exist_ok=True)
        self.db = root / "sketchbook.sqlite3"
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute(
                """CREATE TABLE IF NOT EXISTS works (
                    seq INTEGER PRIMARY KEY, id TEXT UNIQUE, scope TEXT,
                    persona TEXT, owner TEXT, content TEXT
                )"""
            )
            db.execute(
                "CREATE INDEX IF NOT EXISTS works_scope ON works (scope, persona, seq)"
            )

    @staticmethod
    def decode(content: str) -> Work:
        data = json.loads(content)
        return Work(
            **{item.name: data[item.name] for item in fields(Work) if item.name in data}
        )

    def save(self, scope: str, persona: str, owner: str, work: Work, keep: int):
        return bool(self.save_many(scope, persona, owner, [work], keep))

    def save_many(self, scope: str, persona: str, owner: str, works: list[Work], keep: int):
        with closing(sqlite3.connect(self.db)) as db, db:
            inserted = db.executemany(
                "INSERT OR IGNORE INTO works (id, scope, persona, owner, content) VALUES (?, ?, ?, ?, ?)",
                [(
                    work.id,
                    scope,
                    persona,
                    owner,
                    json.dumps(asdict(work), ensure_ascii=False),
                ) for work in works],
            ).rowcount
            if not inserted:
                return 0
            expired = db.execute(
                """SELECT id, content FROM works WHERE scope = ? AND persona = ?
                   ORDER BY seq DESC LIMIT -1 OFFSET ?""",
                (scope, persona, max(1, keep)),
            ).fetchall()
            db.executemany(
                "DELETE FROM works WHERE id = ?", [(item[0],) for item in expired]
            )
        for _, content in expired:
            self.discard_files(self.decode(content))
        return inserted

    def confirm(self, identifier: str) -> bool:
        with closing(sqlite3.connect(self.db)) as db, db:
            changed = db.execute(
                """UPDATE works SET content = json_set(content, '$.delivered', json('true'))
                   WHERE id = ? AND json_extract(content, '$.delivered') = 0""",
                (identifier,),
            )
            return bool(changed.rowcount)

    def recent(
        self, scope: str, persona: str, limit: int = 8, *, viewer: str | None = None
    ) -> list[Work]:
        with closing(sqlite3.connect(self.db)) as db:
            rows = db.execute(
                f"""SELECT content FROM works WHERE scope = ? AND persona = ? AND {VISIBLE}
                    ORDER BY seq DESC LIMIT ?""",
                (scope, persona, viewer or None, limit),
            ).fetchall()
        return [self.decode(content) for (content,) in rows]

    def find(
        self, scope: str, persona: str, reference: str, *, viewer: str | None = None
    ) -> Work | None:
        if not reference or reference.lower() in {"最近", "latest"}:
            works = self.recent(scope, persona, 1, viewer=viewer)
            return works[0] if works else None
        with closing(sqlite3.connect(self.db)) as db:
            row = db.execute(
                f"""SELECT content FROM works WHERE scope = ? AND persona = ? AND id = ? AND {VISIBLE}""",
                (scope, persona, reference.lstrip("#").lower(), viewer or None),
            ).fetchone()
        return self.decode(row[0]) if row else None

    def references(self, scope: str, persona: str, viewer: str | None) -> list[Work]:
        with closing(sqlite3.connect(self.db)) as db:
            rows = db.execute(
                """SELECT content FROM works WHERE scope = ? AND persona = ?
                   AND COALESCE(json_extract(content, '$.delivered'), 1) = 1
                   AND (owner = ? OR json_extract(content, '$.profile.subject') IS NOT 'user-self')
                   ORDER BY seq""",
                (scope, persona, viewer),
            ).fetchall()
        return [self.decode(content) for (content,) in rows]

    def record_visual(self, identifier: str, visual: dict) -> bool:
        with closing(sqlite3.connect(self.db)) as db, db:
            updated = db.execute(
                """UPDATE works SET content = json_set(content, '$.visual', json(?))
                   WHERE id = ? AND json_extract(content, '$.kind') = 'paint'""",
                (json.dumps(visual, ensure_ascii=False), identifier),
            )
            return bool(updated.rowcount)

    def reading_chain(
        self, scope: str, persona: str, work: Work, *, viewer: str | None = None
    ) -> list[Work]:
        """Collect the available chapters of this branch, preferring the selected revisions."""
        chapters = [work]
        seen = {work.id}
        while work.kind == "novel" and work.parent and work.parent not in seen:
            parent = self.find(scope, persona, work.parent, viewer=viewer)
            if not parent or parent.kind != work.kind or parent.title != work.title:
                break
            if parent.chapter == work.chapter - 1:
                chapters.append(parent)
            elif parent.chapter != work.chapter:
                break
            seen.add(parent.id)
            work = parent
        return list(reversed(chapters))

    def remove(self, scope: str, persona: str, owner: str, reference: str) -> bool:
        with closing(sqlite3.connect(self.db)) as db, db:
            removed = db.execute(
                "DELETE FROM works WHERE scope = ? AND persona = ? AND owner = ? AND id = ? RETURNING content",
                (scope, persona, owner, reference.lstrip("#").lower()),
            ).fetchone()
        if removed:
            self.discard_files(self.decode(removed[0]))
        return bool(removed)

    def discard_files(self, work: Work):
        paths = [self.files / (work.id + ".txt")]
        if work.asset:
            paths.append(self.files / work.asset)
        for path in paths:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                # An adapter may still have an attachment open.
                pass
