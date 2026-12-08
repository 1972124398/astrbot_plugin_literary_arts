"""Explicit exchange with the player's private Play Together room."""

import hashlib
import json
import re
from io import BytesIO

from PIL import Image

from .works import Work

TEXT_LIMIT = 6000


def readable(work):
    return not work.asset and bool(work.body.strip()) and len(work.body) <= TEXT_LIMIT


def list_for_room(book, scope, persona, sender):
    works = (work for work in book.recent(scope, persona, -1, viewer=sender) if readable(work))
    items = []
    latest = set()
    for work in works:
        # Offer the latest installment of each serial. Older versions remain in the main work list.
        if work.kind == "novel":
            if work.title in latest:
                continue
            latest.add(work.title)
        items.append({"id": work.id, "title": work.title, "kind": work.kind, "chapter": work.chapter})
        if len(items) == 40:
            break
    return items


def export_for_room(book, scope, persona, sender, reference):
    work = book.find(scope, persona, reference, viewer=sender)
    if not work or not readable(work):
        return []
    chain = book.reading_chain(scope, persona, work, viewer=sender)
    # If an earlier chapter cannot be read in the room, preserve the latest readable run.
    start = max((index + 1 for index, item in enumerate(chain) if not readable(item)), default=0)
    return [{"id": item.id, "title": item.title, "chapter": item.chapter,
             "chapter_title": item.chapter_title, "body": item.body}
            for item in chain[max(start, len(chain) - 100):]]


def save_from_room(book, scope, persona, sender, story, keep):
    room_id = story.get("id", "")
    if not isinstance(room_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", room_id):
        raise ValueError("Invalid story")
    chapters = story.get("chapters", [])
    if not isinstance(chapters, list) or not 1 <= len(chapters) <= 100:
        raise ValueError("Invalid chapter count")
    premise = story.get("premise") or "互动故事"
    title = re.split(r"[。！？\n]", premise.strip(), maxsplit=1)[0][:32] or "互动故事"
    title += " · " + room_id[:6]
    series = hashlib.sha256(json.dumps([scope, persona, sender, room_id], ensure_ascii=False).encode()).hexdigest()
    keep = max(1, min(250, int(keep)))

    def identifier(number):
        return hashlib.sha256(f"{series}:{number}".encode()).hexdigest()[:16]

    pending = []
    for number, chapter in enumerate(chapters, 1):
        if not isinstance(chapter, dict):
            raise ValueError("Invalid chapter")
        text = chapter.get("text")
        name = chapter.get("title")
        if not isinstance(text, str) or not 1 <= len(text.strip()) <= TEXT_LIMIT or not isinstance(name, str):
            raise ValueError("Invalid chapter text")
        pending.append(Work(identifier(number), "novel", title, text.strip(),
                            summary="\n".join(filter(None, [story.get("continuity", "")[-1200:],
                                                             f"本章题目：{name[:70]}"])),
                            theme=premise[:500], parent=identifier(number - 1) if number > 1 else "",
                            chapter=number, delivery_mode="play_together", delivered=False, chapter_title=name[:70]))
    archive = pending[-keep:]
    last_saved = max((index + 1 for index, work in enumerate(archive)
                      if book.find(scope, persona, work.id, viewer=sender)), default=0)
    added = book.save_many(scope, persona, sender, archive[last_saved:], keep)
    latest = archive[-1]
    return {"id": latest.id, "title": latest.title, "chapters": len(chapters), "added": added}


def illustration_bytes(path):
    with Image.open(path) as source, BytesIO() as buffer:
        source.thumbnail((1280, 1280))
        source.convert("RGB").save(buffer, "JPEG", quality=86, optimize=True)
        return buffer.getvalue()
