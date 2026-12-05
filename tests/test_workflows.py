import json
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from astrbot_plugin_literary_arts.media import StudioError
from astrbot_plugin_literary_arts.reading_room import chapter_id, transfer_plan
from astrbot_plugin_literary_arts.works import Sketchbook, Work


class Workflows(unittest.TestCase):
    def test_draft_requires_owner_until_confirmed_and_legacy_stays_shared(self):
        with tempfile.TemporaryDirectory() as directory:
            book = Sketchbook(Path(directory))
            group, persona = "wx:group:art", "author"
            shared = Work("shared", "poem", "已发", "大家都见过。")
            draft = Work("draft", "poem", "未发", "还没送到。", delivered=False)
            book.save(group, persona, "alice", shared, 10)
            book.save(group, persona, "alice", draft, 10)
            # Old rows had no delivery flag.
            with closing(sqlite3.connect(book.db)) as database, database:
                payload = json.loads(
                    database.execute(
                        "SELECT content FROM works WHERE id = ?", (shared.id,)
                    ).fetchone()[0]
                )
                del payload["delivered"]
                database.execute(
                    "UPDATE works SET content = ? WHERE id = ?",
                    (json.dumps(payload), shared.id),
                )
            self.assertEqual(
                [w.id for w in book.recent(group, persona, viewer="bob")], [shared.id]
            )
            self.assertIsNone(book.find(group, persona, draft.id, viewer="bob"))
            self.assertEqual(book.find(group, persona, "", viewer="alice").id, draft.id)
            self.assertEqual(book.find(group, persona, "", viewer="bob").id, shared.id)
            self.assertTrue(book.confirm(draft.id))
            self.assertFalse(book.confirm(draft.id))
            self.assertEqual(book.find(group, persona, "", viewer="bob").id, draft.id)

    def test_switch_retry_resumes_matched_chapters(self):
        one, two, three = (
            Work(str(i), "novel", "夜校", f"第{i}章正文", chapter=i)
            for i in range(1, 4)
        )
        state = {
            "serial": False,
            "latest_id": chapter_id(two),
            "chapters": [
                {"id": chapter_id(one) + "-" + three.id},
                {"id": chapter_id(two)},
            ],
        }
        self.assertEqual(
            transfer_plan(state, [one, two, three], True),
            ([three], chapter_id(two), "append"),
        )
        state["chapters"][0]["id"] = "another-version"
        with self.assertRaises(StudioError):
            transfer_plan(state, [one, two, three], False)


if __name__ == "__main__":
    unittest.main()
