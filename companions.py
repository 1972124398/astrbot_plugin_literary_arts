"""Optional links to the W1 companions already loaded by AstrBot."""

import copy
import hashlib
import json
import time
from contextlib import contextmanager
from uuid import uuid4

from astrbot.api import logger
from astrbot.core.star.session_plugin_manager import SessionPluginManager

from .media import StudioError
from .works import conversation_key

NAME = "astrbot_plugin_literary_arts"
ROLES = (
    "short_term_mood",
    "play_together",
    "self_amusement",
    "self_cognition",
    "daily_routine",
    "you_lai_you_wang",
    "active_sticker",
)


def genuine_message(event):
    extra = event.get_extra
    packet = extra("w1_event")
    if isinstance(packet, dict) and (
        packet.get("is_user_message") is False or packet.get("type") == "task_event"
    ):
        return False
    if any(
        extra(key)
        for key in (
            "codex_bridge",
            "play_together",
            "self_amusement",
            "you_lai_you_wang",
            "daily_routine",
            "self_cognition",
        )
    ):
        return False
    message_id = str(getattr(event.message_obj, "message_id", ""))
    return not message_id.startswith(("codex-job:", "codex-report:", "proactive:"))


class Companions:
    def __init__(self, context, config):
        self.context, self.config = context, config

    @property
    def options(self):
        return self.config.get("companions", {})

    async def enabled_for(self, origin, name):
        allowed = self.context.get_config(umo=origin).get("plugin_set", ["*"])
        star = self.context.get_registered_star(name)
        if not any(
            value in allowed for value in ("*", name, getattr(star, "plugin_id", None))
        ):
            return False
        return await SessionPluginManager.is_plugin_enabled_for_session(origin, name)

    async def peers(self, origin):
        if not self.options.get("enabled", True):
            return {}
        available = {}
        allowed = self.context.get_config(umo=origin).get("plugin_set", ["*"])
        for role in ROLES:
            name = "astrbot_plugin_" + role
            star = self.context.get_registered_star(name)
            if not star or not star.activated:
                continue
            peer = star.star_cls
            config = getattr(peer, "config", {})
            if (
                peer is None
                or getattr(peer, "closing", False)
                or not config.get("enabled", True)
            ):
                continue
            if not config.get("interop_enabled", True):
                continue
            if (
                "*" not in allowed
                and name not in allowed
                and getattr(star, "plugin_id", None) not in allowed
            ):
                continue
            if await SessionPluginManager.is_plugin_enabled_for_session(origin, name):
                available[role] = peer
        return available

    @staticmethod
    def read(peer, method, *args, **kwargs):
        try:
            call = getattr(peer, method, None)
            result = call(*args, **kwargs) if call else None
            return result if isinstance(result, dict) else {}
        except Exception as error:  # noqa: BLE001
            logger.debug(
                "Literary Arts companion note unavailable (%s)", type(error).__name__
            )
            return {}

    @staticmethod
    def play_result(play, origin, sender):
        lookup = getattr(play, "result_for", None)
        if lookup and sender:
            try:
                return lookup(origin, sender)
            except Exception as error:  # noqa: BLE001
                logger.debug(
                    "Literary Arts game result unavailable (%s)", type(error).__name__
                )
        return None

    def listening_background(self, play, origin, sender):
        novel = getattr(getattr(play, "web", None), "novel", None)
        heard = self.read(novel, "context", origin, sender)
        if heard.get("last_heard"):
            return {
                key: heard[key]
                for key in ("title", "chapter", "chapter_title", "last_heard")
                if key in heard
            }
        return {}

    def story_background(self, play, event):
        """Only borrow a story that this sender has actually played."""
        room_for = getattr(play, "room_for", None)
        sender = event.get_sender_id()
        if room_for and sender:
            try:
                room = room_for(event)
                if room and room.player_id == sender and room.game == "story":
                    lines = room.data.get("lines", [])
                    if lines:
                        return lines
            except Exception as error:  # noqa: BLE001
                logger.debug(
                    "Literary Arts live story unavailable (%s)", type(error).__name__
                )
        result = self.play_result(play, event.unified_msg_origin, sender)
        room = getattr(result, "last_room", None) or {}
        return (
            room.get("view", {}).get("story", []) if room.get("game") == "story" else []
        )

    def source(self, peers, event, action, theme):
        play = peers.get("play_together") if self.options.get("play", True) else None
        if action == "adapt_game":
            interactive = self.read(play, "companion_interactive_story", event.unified_msg_origin, event.get_sender_id())
            if self.options.get("play", True) and interactive.get("chapters"):
                return {"互动故事": interactive}
            lines = self.story_background(play, event)
            if not lines:
                raise StudioError(
                    "没找到你在「陪它玩」写过的故事。可以先接几句，或完成一章互动故事。"
                )
            return {
                "接龙原句": [
                    line[:350] for line in lines[-20:] if isinstance(line, str)
                ]
            }
        if action == "adapt_listening":
            if event.get_group_id() or ":GroupMessage:" in event.unified_msg_origin:
                raise StudioError("这条指令只在原来听书的私聊里使用。")
            heard = self.listening_background(
                play, event.unified_msg_origin, event.get_sender_id()
            )
            if not heard:
                raise StudioError(
                    "没找到你刚听过的小说片段。先在「陪它玩」的小屋听一段，再回来续写。"
                )
            return {"听众实际听过的小说片段": heard}
        if action != "sticker_paint":
            return {}
        sticker = (
            peers.get("active_sticker") if self.options.get("stickers", True) else None
        )
        catalog = self.read(
            sticker, "companion_sticker_catalog", event.unified_msg_origin
        )
        packs = [pack for pack in catalog.get("packs", []) if isinstance(pack, dict)]
        packs = sorted(
            packs,
            key=lambda pack: bool(pack.get("name") and pack["name"] in theme),
            reverse=True,
        )
        if not packs:
            raise StudioError(
                "这儿还没有可联动的表情包。可以先到「主动表情」整理风格包，或用 /文艺 画 自由画。"
            )
        pack = packs[0]
        items = [
            item["description"][:180]
            for item in catalog.get("items", [])
            if isinstance(item, dict)
            and item.get("pack_id") == pack.get("id")
            and isinstance(item.get("description"), str)
            and item["description"]
        ][:4]
        return {
            "表情包风格参考": {
                "名称": pack.get("name", ""),
                "风格": pack.get("description", ""),
                "图像描述": items,
            }
        }

    def background(self, peers, origin, persona, sender, group):
        background = {}
        if self.options.get("mood", True):
            mood = self.read(peers.get("short_term_mood"), "companion_snapshot", origin)
            if mood:
                strong = sorted(
                    mood.get("levels", {}).items(),
                    key=lambda pair: pair[1],
                    reverse=True,
                )[:4]
                background["落笔时的心情"] = {
                    "底色": mood.get("ambient_emotion"),
                    "此刻较明显的情绪": [name for name, level in strong if level > 0],
                }
        if self.options.get("play", True):
            play = peers.get("play_together")
            result = self.play_result(play, origin, sender)
            recent_game = getattr(result, "last_result", "")
            if not recent_game and not group:
                recent_game = self.read(play, "companion_snapshot", origin).get(
                    "last_game", ""
                )
            if recent_game:
                background["最近一起玩的结果"] = recent_game
            if self.options.get("listening", False) and not group:
                heard = self.listening_background(play, origin, sender)
                if heard:
                    background["同一位听众刚听过的小说"] = heard
        if self.options.get("memory", False) and not group:
            mind = self.read(
                peers.get("self_cognition"),
                "companion_snapshot",
                origin,
                persona=persona,
            )
            if mind.get("character"):
                background["这个人格的长期性格与偏好"] = mind["character"]
            if sender:
                identity = json.dumps(
                    [origin.split(":", 1)[0], str(sender)], ensure_ascii=False
                )
                actor = "user:" + hashlib.sha256(identity.encode()).hexdigest()[:24]
                familiar = self.read(
                    peers.get("self_cognition"),
                    "companion_memory",
                    origin,
                    persona=persona,
                    actor=actor,
                )
                if familiar.get("records"):
                    background["和这位搭档实际聊过的旧事"] = [
                        record["text"][:250]
                        for record in familiar["records"][-3:]
                        if isinstance(record.get("text"), str)
                    ]
                routine = self.read(
                    peers.get("daily_routine"),
                    "companion_memory",
                    origin,
                    persona=persona,
                    actor=actor,
                )
                if routine.get("context_enabled", True) and routine.get("records"):
                    background["这位搭档的日常小事"] = [
                        record.get("value") or record.get("text")
                        for record in routine["records"][:3]
                        if record.get("value") or record.get("text")
                    ]
        return background

    @staticmethod
    def publish(peers, kind, origin, data, *, event_id=""):
        packet = {
            "version": 1,
            "source": "literary_arts",
            "kind": kind,
            "origin": origin,
            "id": event_id or uuid4().hex,
            "time": time.time(),
            "data": data,
        }
        for role, peer in peers.items():
            if kind == "leisure_experience" and role != "short_term_mood":
                continue
            receive = getattr(peer, "companion_observe", None)
            if receive:
                try:
                    receive(copy.deepcopy(packet))
                except Exception as error:  # noqa: BLE001
                    logger.debug(
                        "Literary Arts companion event unavailable (%s)",
                        type(error).__name__,
                    )

    @contextmanager
    def drafting(self, peers, origin, *, command):
        if not peers or not self.options.get("coordinate", True):
            yield
            return
        state = getattr(self.context, "_w1_companion_v1", None)
        if state is None:
            state = {
                "turns": {},
                "revision": 0,
                "idle": None,
                "last_sent": 0,
                "seen": {},
            }
            self.context._w1_companion_v1 = state
        token = "literary-arts:" + uuid4().hex
        state["revision"] += 1
        state["turns"][token] = {NAME: time.monotonic() + 900}
        try:
            if command:
                self.publish(peers, "human_activity", origin, {})
            yield
        finally:
            state["turns"].pop(token, None)

    def mark_sent(self, peers):
        state = getattr(self.context, "_w1_companion_v1", None)
        if peers and state and self.options.get("coordinate", True):
            state["last_sent"] = time.time()

    def delivered(self, peers, origin, work, voice, user_text, *, command):
        self.mark_sent(peers)
        data = {
            "action": "闲时创作并分享" if work.delivery_mode == "idle" else "一起创作",
            "work_id": work.id,
            "title": work.title,
            "form": work.kind,
            "chapter": work.chapter,
            "persona_id": voice.id,
            "persona": voice.prompt,
            "mode": work.delivery_mode,
            "handled_by_chat": not command and work.delivery_mode != "idle",
            "human_text": user_text[:500],
        }
        packet = {
            "version": 1,
            "source": "literary_arts",
            "kind": "creative_work",
            "origin": origin,
            "id": "literary-arts:" + work.id,
            "time": time.time(),
        }
        for role, option in (
            ("self_cognition", "share_cognition"),
            ("short_term_mood", "share_mood"),
        ):
            if not self.options.get(option, True):
                continue
            peer = peers.get(role)
            if peer is None or not getattr(peer, "config", {}).get(
                "link_literary_arts", True
            ):
                continue
            receive = getattr(peer, "companion_creative_work", None)
            if receive:
                try:
                    receive(copy.deepcopy(packet | {"data": data}))
                except Exception as error:  # noqa: BLE001
                    logger.debug(
                        "Literary Arts delivery receipt unavailable (%s)",
                        type(error).__name__,
                    )
            elif role == "short_term_mood":
                aside = (
                    work.aside
                    if self.config.get("writing", {}).get("author_asides", True)
                    else ""
                )
                self.publish(
                    {role: peer},
                    "leisure_experience",
                    origin,
                    data
                    | {
                        "idea": work.title,
                        "reply": aside or f"完成了作品《{work.title}》",
                        "summary": "作品中的角色、情节和歌词是创作素材。",
                    },
                    event_id=packet["id"],
                )

    @staticmethod
    def origin_scope(event):
        group = event.get_group_id()
        return (
            event.get_platform_id() + ":group:" + str(group)
            if group
            else conversation_key(event.unified_msg_origin)
        )
