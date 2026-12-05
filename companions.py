"""Optional links to the W1 companions already loaded by AstrBot."""

import copy
import hashlib
import json
import time
from contextlib import contextmanager
from uuid import uuid4

from astrbot.api import logger
from astrbot.core.star.session_plugin_manager import SessionPluginManager

from .works import conversation_key

NAME = "astrbot_plugin_literary_arts"
ROLES = (
    "short_term_mood",
    "play_together",
    "self_amusement",
    "self_cognition",
    "daily_routine",
    "you_lai_you_wang",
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
            game = self.read(play, "companion_snapshot", origin)
            if game.get("last_game"):
                background["最近一起玩的结果"] = game["last_game"]
            if self.options.get("listening", False) and not group:
                novel = getattr(getattr(play, "web", None), "novel", None)
                heard = self.read(novel, "context", origin, sender)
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
    def publish(peers, kind, origin, data):
        packet = {
            "version": 1,
            "source": "literary_arts",
            "kind": kind,
            "origin": origin,
            "id": uuid4().hex,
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

    def delivered(self, peers, origin, work, persona, user_text):
        state = getattr(self.context, "_w1_companion_v1", None)
        if peers and state and self.options.get("coordinate", True):
            state["last_sent"] = time.time()
        if self.options.get("share_mood", True):
            self.publish(
                peers,
                "leisure_experience",
                origin,
                {
                    "action": "一起创作",
                    "idea": work.title,
                    "persona": persona,
                    "human_text": user_text[:500],
                    "reply": work.aside or f"完成了作品《{work.title}》",
                    "summary": "这是一次共同创作。作品中的角色、情节和歌词都是创作素材。",
                },
            )

    @staticmethod
    def origin_scope(event):
        group = event.get_group_id()
        return (
            event.get_platform_id() + ":group:" + str(group)
            if group
            else conversation_key(event.unified_msg_origin)
        )
