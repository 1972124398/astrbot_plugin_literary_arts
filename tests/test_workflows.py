import json
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from astrbot_plugin_literary_arts.continuity import candidates, reference_image, visual_profile
from astrbot_plugin_literary_arts.creation import parse_work
from astrbot_plugin_literary_arts.media import StudioError
from astrbot_plugin_literary_arts.play_bridge import export_for_room, list_for_room, save_from_room
from astrbot_plugin_literary_arts.reading_room import chapter_id, transfer_plan
from astrbot_plugin_literary_arts.works import Sketchbook, Work


class Workflows(unittest.TestCase):
    def test_saved_room_chapters_are_private_serial_and_append_without_duplicates(self):
        with tempfile.TemporaryDirectory() as directory:
            book = Sketchbook(Path(directory))
            story = {"id": "room-123", "premise": "雨夜的车站。", "chapters": [
                {"title": "来信", "text": "第一章原文。"}, {"title": "回信", "text": "第二章原文。"}]}
            first = save_from_room(book, "chat", "persona", "alice", story, 10)
            self.assertEqual(first["added"], 2)
            self.assertEqual(save_from_room(book, "chat", "persona", "alice", story, 10)["added"], 0)
            self.assertEqual(list_for_room(book, "chat", "persona", "bob"), [])
            self.assertEqual(list_for_room(book, "chat", "other-persona", "alice"), [])
            self.assertEqual(list_for_room(book, "chat", "persona", "alice")[0]["id"], first["id"])
            self.assertEqual([chapter["body"] for chapter in export_for_room(book, "chat", "persona", "alice", first["id"])],
                             ["第一章原文。", "第二章原文。"])
            story["chapters"].append({"title": "回家", "text": "新的一章。"})
            latest = save_from_room(book, "chat", "persona", "alice", story, 10)
            self.assertEqual(latest["added"], 1)
            self.assertEqual(len(book.recent("chat", "persona", viewer="alice")), 3)
            self.assertEqual(list_for_room(book, "chat", "persona", "alice")[0]["chapter"], 3)

    def test_recognized_old_picture_can_be_found_and_reused(self):
        with tempfile.TemporaryDirectory() as directory:
            book = Sketchbook(Path(directory))
            picture = Work("whale", "paint", "尾巴翘翘", "", asset="whale.png")
            path = book.files / picture.asset
            path.touch()
            book.save("chat", "persona", "alice", picture, 10)
            visual = visual_profile(
                'JSON：{"names":["小鲸鱼"],"style":"蜡笔","tags":["米饭"]}'
            )
            self.assertTrue(book.record_visual(picture.id, visual))
            works = book.references("chat", "persona", "alice")
            self.assertEqual(candidates(works, "蜡笔", None, matches_only=True), works)
            ranked = candidates(works, "再画小鲸鱼", None)
            new = Work("new", "paint", "鲸鱼游泳", "", reference_id=picture.id)
            self.assertEqual(reference_image(new, None, ranked, book.files), path)
            new.theme = "给它设计全新形象"
            self.assertIsNone(reference_image(new, None, ranked, book.files))

    def test_self_stories_have_stable_identity_with_sender_isolation(self):
        with tempfile.TemporaryDirectory() as directory:
            book = Sketchbook(Path(directory))
            story = parse_work(
                '{"body":"她总爱逗人笑。","profile":{"personality":"俏皮，爱开玩笑"}}',
                "story", "写你自己的故事", None, "create",
            )
            portrait = parse_work("画像", "paint", "画我自己", None, "create")
            book.save("group", "persona", "alice", story, 10)
            book.save("group", "persona", "alice", portrait, 10)
            self.assertEqual(book.references("group", "persona", "alice"), [story, portrait])
            self.assertEqual(book.references("group", "persona", "bob"), [story])
            self.assertEqual(candidates([story], "画你自己", None), [story])
            self.assertEqual(candidates([story], "写我自己的故事", None), [])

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
