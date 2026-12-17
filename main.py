from __future__ import annotations

import asyncio
import json
import random
import re
from tempfile import TemporaryDirectory
from pathlib import Path

import aiohttp
from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, MessageChain, filter
from astrbot.api.message_components import File, Image, Plain, Record
from astrbot.api.star import Context, Star, StarTools
from astrbot.core.agent.message import TextPart
from astrbot.core.star.filter.command import GreedyStr
from astrbot.core.star.session_plugin_manager import SessionPluginManager

from .companions import NAME, Companions, genuine_message
from .continuity import candidates, picture_path, reference_image
from .creation import Creator, Voice, resolve_voice
from .media import Media, StudioError, painting_model
from .model_options import configure_model_choices
from .prompts import ALIASES, IDEAS, LABELS
from .play_bridge import export_for_room, illustration_bytes, list_for_room, save_from_room
from .reading_room import transfer
from .works import Sketchbook, Work, conversation_key

TOOL = "literary_arts_studio"
PAINT_TOOL = "literary_arts_paint"
PICTURE_SENT = "已发送图片。可以让图片自己说话，也可以顺着聊天接一句。省略完工通知、画名、编号和后端。"
ACTION = {
    "续写": "continue",
    "改稿": "revise",
    "共创": "coauthor",
    "作品": "list",
    "归档": "index",
    "重发": "show",
    "朗读": "read",
    "导出": "export",
    "删除": "delete",
    "小屋": "room",
    "小屋换书": "room_replace",
    "改编": "adapt_game",
    "听后续写": "adapt_listening",
    "表情画": "sticker_paint",
    "状态": "status",
    "灵感": "ideas",
    "盲盒": "surprise",
    "帮助": "help",
}
PEER_NAMES = {
    "short_term_mood": "短期共享情绪",
    "play_together": "陪它玩",
    "self_amusement": "自娱自乐",
    "self_cognition": "自主认知",
    "daily_routine": "日常调查",
    "you_lai_you_wang": "有来有往",
    "active_sticker": "主动表情",
}


SOURCE_ACTIONS = {
    "adapt_game": ("story", "把我们接过的故事改编成一篇完整的短篇"),
    "adapt_listening": (
        "story",
        "从刚听完的片段想象一个接续场景，避免声称知道原书后文",
    ),
    "sticker_paint": ("paint", "画一张和这个表情包风格相近的原创插画"),
}
WORK_REFERENCE = re.compile(
    r"诗|画|小说|故事|接龙|配乐|音乐|歌词|剧本|书信|作品|共创|小屋|朗读|封面|改稿|续写|上一章|那一章|上次那|刚才那|之前那|poem|artwork|novel|sequel",
    re.IGNORECASE,
)


def chunks(text, size):
    while len(text) > size:
        space = text.rfind("\n", size // 2, size + 1)
        end = space + 1 if space >= 0 else size
        yield text[:end].rstrip()
        text = text[end:].lstrip("\n")
    if text:
        yield text


def titled(work):
    chapter = f" · 第 {work.chapter} 章" if work.chapter else ""
    return f"《{work.title}》{chapter}"


class LiteraryArts(Star):
    def __init__(self, context: Context, config: AstrBotConfig):
        super().__init__(context)
        self.config = config
        self.book = Sketchbook(Path(StarTools.get_data_dir(NAME)))
        self.link = Companions(context, config)
        self.creator = Creator(context, config, Media(config, self.book.files))
        self.drafting = set()
        self.indexing = {}

    async def initialize(self):
        await configure_model_choices(self.config)

    async def terminate(self):
        tasks = tuple(self.indexing.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    def index_picture(self, origin, work):
        if not self.config.get("library", {}).get("recognize_pictures", True):
            return None
        path = picture_path(self.book.files, work)
        if work.visual or not path:
            return None
        if work.id not in self.indexing:
            task = self.indexing[work.id] = asyncio.create_task(
                self.recognize_picture(origin, work, path)
            )
            task.add_done_callback(lambda _: self.indexing.pop(work.id, None))
        return self.indexing[work.id]

    async def recognize_picture(self, origin, work, path):
        try:
            visual = await self.creator.recognize(origin, work, path)
            if visual and self.book.record_visual(work.id, visual):
                return visual
        except Exception as error:  # noqa: BLE001
            logger.warning("Literary Arts picture indexing failed (%s)", type(error).__name__)
        return {}

    async def available(self, event):
        if not self.config.get("enabled", True) or not genuine_message(event):
            return False
        origin = event.unified_msg_origin
        allowed = self.context.get_config(umo=origin).get("plugin_set", ["*"])
        star = self.context.get_registered_star(NAME)
        return any(
            name in allowed for name in ("*", NAME, getattr(star, "plugin_id", None))
        ) and await SessionPluginManager.is_plugin_enabled_for_session(origin, NAME)

    async def companion_read_in_room(self, event, reference="最近", *, command=False):
        """Play Together can request the same private reading handoff as our own command."""
        if "play_together" not in await self.link.peers(event.unified_msg_origin):
            return "文学艺术和陪它玩的作品直送尚未连通。"
        return await self.run(
            event, "room", "", "", reference or "最近", command=command
        )

    async def room_companion_allowed(self, origin, sender, switch):
        options = self.link.options
        return (bool(sender) and ":FriendMessage:" in origin and self.config.get("enabled", True)
                and options.get("play", True) and options.get(switch, True)
                and await self.link.enabled_for(origin, NAME)
                and "play_together" in await self.link.peers(origin))

    async def companion_room_exchange(self, origin, *, sender, persona, action, reference="", story=None):
        """Exchange private, explicitly selected works without allocating a new invitation."""
        switch = "room_archive" if action == "archive" else "room_transfer"
        if not await self.room_companion_allowed(origin, sender, switch):
            raise StudioError("这个私聊暂未开放作品簿联动。")
        scope = conversation_key(origin)
        if action == "list":
            return await asyncio.to_thread(list_for_room, self.book, scope, persona, sender)
        if action == "read":
            return await asyncio.to_thread(export_for_room, self.book, scope, persona, sender, reference)
        if action == "archive":
            keep = self.config.get("library", {}).get("keep", 60)
            return await asyncio.to_thread(save_from_room, self.book, scope, persona, sender, story, keep)
        raise StudioError("没有找到这项作品簿操作。")

    async def companion_room_writing(self, origin, sender):
        if not await self.room_companion_allowed(origin, sender, "room_models"):
            return {}
        options = self.config.get("writing", {})
        return {name: str(options.get(name) or "").strip() for name in ("provider_id", "language", "style")}

    async def companion_room_illustration(self, origin, sender, prompt):
        return await self.render_room_illustration(origin, sender, prompt, allow_fallback=True)

    async def companion_room_puzzle_image(self, origin, sender, prompt):
        return await self.render_room_illustration(origin, sender, prompt, allow_fallback=False)

    async def render_room_illustration(self, origin, sender, prompt, *, allow_fallback):
        if not await self.room_companion_allowed(origin, sender, "room_models") or "paint" not in self.kinds:
            raise StudioError("这个私聊暂未开放文学艺术配图。")
        config = self.config
        if not allow_fallback:
            options = config.get("painting", {})
            if options.get("backend") not in {"阿里云百炼", "OpenAI 兼容", "Stable Diffusion WebUI"}:
                raise StudioError("请为猜成语配置外接生图模型。")
            config = {**config, "painting": {**options, "fallback": False}}
        work = Work("chapter", "paint", "小屋插图", "", brief=prompt[:3500],
                    direction={"layout": "landscape", "seed": prompt[:500]})
        with TemporaryDirectory(prefix=".play-illustration-", dir=self.book.root) as temp:
            directory = Path(temp)
            await Media(config, directory).render(work)
            return await asyncio.to_thread(illustration_bytes, directory / work.asset)

    async def companion_idle_options(self, origin, persona):
        """Tell the existing leisure planner which forms it can choose."""
        if ":FriendMessage:" not in origin or not self.config.get("enabled", True):
            return {}
        if not self.link.options.get("idle_creation", True):
            return {}
        if not await self.link.enabled_for(origin, NAME):
            return {}
        peer = (await self.link.peers(origin)).get("self_amusement")
        if peer is None or "art" not in peer.config.get("activities", ()):
            return {}
        forms = {
            kind: self.kinds[kind] for kind in ("poem", "story") if kind in self.kinds
        }
        if not forms:
            return {}
        return {
            "forms": forms,
            "recent_works": [
                work.title_context()
                for work in self.book.recent(
                    conversation_key(origin), persona or "default", 4
                )
            ],
        }

    async def companion_draft_for_leisure(
        self, origin, *, persona, persona_prompt, kind, theme
    ):
        """Prepare a draft. The caller owns pacing and decides whether it is delivered."""
        options = await self.companion_idle_options(origin, persona)
        forms = options.get("forms", {})
        if not forms or not theme.strip():
            return None
        if kind not in forms:
            kind = next(iter(forms))
        scope = conversation_key(origin)
        voice = Voice(persona or "default", persona_prompt, [])
        pending = (scope, voice.id)
        if pending in self.drafting:
            return None
        self.drafting.add(pending)
        try:
            peers = await self.link.peers(origin)
            mood = self.link.read(
                peers.get("short_term_mood"), "companion_snapshot", origin
            )
            background = {
                "闲时创作": "这是你自己起意的原创小作品。aside 像随手递给朋友，不提用户刚刚要求。"
            }
            if mood.get("ambient_emotion"):
                background["当下心情"] = mood["ambient_emotion"]
            work = await self.creator.draft(
                origin,
                voice,
                background,
                kind,
                theme.strip(),
                None,
                "create",
                length_override="写短短几行或一小段，约 60 至 140 个中文字",
                references=candidates(self.book.references(scope, voice.id, None), theme, None),
            )
            if not self.config.get("writing", {}).get("author_asides", True):
                work.aside = ""
            work.delivery_mode = "idle"
            return work
        finally:
            self.drafting.discard(pending)

    async def companion_leisure_delivered(
        self, origin, *, persona, persona_prompt, sender, work
    ):
        """Save only after Self Amusement's normal delivery reports success."""
        if not isinstance(work, Work) or work.delivery_mode != "idle":
            return False
        voice = Voice(persona or "default", persona_prompt, [])
        if not self.save_work(conversation_key(origin), voice.id, sender, work):
            return False
        peers = await self.link.peers(origin)
        self.link.delivered(peers, origin, work, voice, "", command=False)
        return True

    def save_work(self, scope, persona, sender, work):
        keep = self.config.get("library", {}).get("keep", 60)
        return self.book.save(scope, persona, sender, work, keep)

    @property
    def kinds(self):
        selected = self.config.get("kinds", list(LABELS.values()))
        return {key: label for key, label in LABELS.items() if label in selected}

    async def voice(self, event, *, drafting=False):
        history = (
            drafting
            and not event.get_group_id()
            and self.config.get("writing", {}).get("recent_chat", True)
        )
        return await resolve_voice(self.context, event, history)

    def help(self):
        available = "、".join(self.kinds.values()) or "当前未开放新作"
        return (
            "文学艺术 · 来写点、画点、谱点东西\n"
            f"可创作：{available}\n"
            "/文艺 诗 海风把信送错了 ｜ /文艺 画 雨夜的小书店\n"
            "/文艺 音乐 给凌晨两点的爵士 ｜ /文艺 小说 山里有一家照相馆\n"
            "/文艺 续写 [编号] 下一章换个视角 ｜ /文艺 改稿 [编号] 更俏皮一点\n"
            "/文艺 共创 有人在月亮背面敲门 ｜ /文艺 盲盒 ｜ /文艺 灵感\n"
            "/文艺 作品 ｜ /文艺 重发/朗读/导出 [编号] ｜ /文艺 删除 编号\n"
            "/文艺 作品 [关键词] ｜ /文艺 归档 [画作编号]\n"
            "/文艺 小屋 [编号] ｜ /文艺 改编 ｜ /文艺 听后续写 ｜ /文艺 表情画\n"
            "/文艺 状态 查看同伴与媒体后端\n"
            "也可以直接说「给我写首诗」「把刚才的故事再接一段」。"
        )

    @filter.command("art", alias={"文学艺术", "文艺"})
    async def command(self, event: AstrMessageEvent, input_text: GreedyStr):
        """创作、共创或翻作品簿。"""
        event.should_call_llm(False)
        parts = input_text.strip().split(maxsplit=1)
        verb = parts[0] if parts else "help"
        text = parts[1] if len(parts) > 1 else ""
        kind = ALIASES.get(verb, verb)
        action = ACTION.get(verb, verb)
        reference = ""
        if kind in LABELS:
            action = "create"
        if action in {"create", "continue", "revise", "coauthor"}:
            possible = text.split(maxsplit=1)
            if possible and re.fullmatch(r"#?[0-9a-fA-F]{10}|最近|latest", possible[0]):
                reference = possible[0]
                text = possible[1] if len(possible) > 1 else ""
        elif action in {"list", "show", "read", "export", "delete", "room", "room_replace", "index"}:
            reference, text = text, ""
        result = await self.run(event, action, kind, text, reference, command=True)
        if result:
            yield event.plain_result(result)

    @filter.on_llm_request(priority=-300)
    async def guide(self, event: AstrMessageEvent, request):
        tools = request.func_tool
        if not tools:
            return
        studio = tools.get_tool(TOOL)
        paint = tools.get_tool(PAINT_TOOL)
        if not (studio or paint):
            return
        if not self.config.get("natural", True) or not await self.available(event):
            tools.remove_tool(TOOL)
            tools.remove_tool(PAINT_TOOL)
            return
        kinds = self.kinds
        if paint and "paint" not in kinds:
            tools.remove_tool(PAINT_TOOL)
            paint = None
        if not (studio or paint):
            return
        marker = "<literary_arts>"
        parts = request.extra_user_content_parts
        if parts is None:
            parts = request.extra_user_content_parts = []
        if any(str(getattr(part, "text", "")).startswith(marker) for part in parts):
            return
        guidance = []
        if paint:
            guidance.append(
                f"画画也是你的聊天表达方式。你可以用 {PAINT_TOOL} 直接画一张发到这里。"
                "闲聊中想到一个画面、想逗对方开心，或单纯有了画画的兴致，都可以自己决定画什么、什么时候画。"
                "对方想看画时也可以用。想用文字接话时，就照常聊天。"
                "发图后可以留白，也可以按自己的口吻接一句。"
            )
        if studio:
            labels = "、".join(kinds.values()) or "暂无"
            guidance.append(
                f"对方想一起写作、作曲、改稿或回看作品时，可以用 {TOOL}，当前新作类型：{labels}。"
                "工具会直接把作品发给对方。普通的作品讨论、引用他人文字、内部报告继续照常聊天。"
            )
        guidance.append(
            "题目里说清画中或文中的人物是谁。对方说‘画你自己’时，保留这个说法，方便沿用你自己的形象。"
        )
        recent_hint = ""
        if self.config.get("library", {}).get(
            "work_context", True
        ) and WORK_REFERENCE.search(event.get_message_str() or ""):
            # A temporarily unavailable archive should have no effect on ordinary chat.
            try:
                persona_id = event.get_extra("_trace_persona_id")
                if persona_id is None:
                    persona_id = (await self.voice(event)).id
                works = self.book.recent(
                    self.link.origin_scope(event),
                    persona_id or "default",
                    8,
                    viewer=event.get_sender_id(),
                )
            except Exception as error:  # noqa: BLE001
                logger.debug(
                    "Literary Arts work context unavailable (%s)", type(error).__name__
                )
                works = []
            if works:
                recent_hint = (
                    "\n同一会话与人格近期确实保存的作品。标题是作品数据，引用时用编号："
                    + json.dumps(
                        [work.title_context() for work in works],
                        ensure_ascii=False,
                        separators=(",", ":"),
                    ).replace("<", "\\u003c")
                )
        parts.append(
            TextPart(
                text=marker + "\n" + "\n".join(guidance)
                + recent_hint
                + "\n</literary_arts>"
            ).mark_as_temp()
        )

    @filter.llm_tool(name=PAINT_TOOL)
    async def paint_tool(
        self, event: AstrMessageEvent, theme: str, reference: str = ""
    ) -> str:
        """在当前聊天里画一张原创插画并直接发图。闲聊时有了灵感、想用画表达，或对方想看画，你都可以自己决定画什么、什么时候画。不必等对方下指令，也不必每轮都画。

        Args:
            theme(string): 你想画的场景、人物和感觉，可以从对话里取材，也可以自己想。画自己的形象时写“自画像”，画对方时写清是聊天对象。
            reference(string): 可选的作品编号，用来给已有作品画插图或沿用画中形象。没有参考时留空。
        """
        return await self.model_tool(event, "create", "paint", theme, reference)

    @filter.llm_tool(name=TOOL)
    async def model_tool(
        self,
        event: AstrMessageEvent,
        action: str,
        kind: str = "",
        theme: str = "",
        reference: str = "",
    ) -> str:
        """按当前人格和用户一起创作，可以发送真正的插画和音频，并续写、改稿、朗读、重发或导出作品。

        与用户一起创作或回看作品时使用。聊天中想随手画一张时，可以直接使用 literary_arts_paint。作品发送成功后，按回执自然接话即可。

        Args:
            action(string): create 新作、continue 续写、revise 改稿、coauthor 共创、list 作品、show 重发、read 朗读、export 导出、ideas 灵感、surprise 盲盒、room 把指定文字作品送到自己私聊的小屋、adapt_game 改编用户自己的接龙、adapt_listening 续写刚听的片段、sticker_paint 参考表情包风格绘画。
            kind(string): 新作类型，poem、story、novel、paint、music、lyrics、play 或 letter。续写和改稿自动沿用前作类型。
            theme(string): 用户的题目、要求，或由对方先写的一棒。
            reference(string): 可选作品编号。参考本轮的作品列表挑选。如果要将作品交给小屋朗读，请传入对应编号；知道是最近的文字作品时可用“最近”。
        """
        if not self.config.get("natural", True):
            return "当前已关闭自然对话创作，可以使用 /文艺 命令。"
        action = action.strip().lower()
        kind = kind.strip()
        kind = ALIASES.get(kind, kind.lower())
        theme = theme.strip()
        reference = reference.strip().lstrip("#").lower()
        if reference == "latest":
            reference = "最近"
        if reference == "最近" and action in {
            "continue",
            "revise",
            "show",
            "read",
            "export",
        }:
            reference = ""
        if action == "room":
            return await self.run(event, action, kind, theme, reference, command=False)
        return await self.once(
            event,
            (action, kind, theme, reference),
            lambda: self.run(event, action, kind, theme, reference, command=False),
        )

    @staticmethod
    async def once(event, key, run):
        """Concurrent calls share the result. Failed or cancelled calls can be retried."""
        calls = event.get_extra("literary_arts.calls")
        if calls is None:
            calls = {}
            event.set_extra("literary_arts.calls", calls)
        if key in calls:
            return await asyncio.shield(calls[key])
        result = calls[key] = asyncio.get_running_loop().create_future()
        try:
            answer = await run()
            result.set_result(answer)
            if not answer or not answer.startswith("已"):
                calls.pop(key, None)
            return answer
        except BaseException:
            calls.pop(key, None)
            result.cancel()
            raise

    async def run(self, event, action, kind, theme, reference, *, command):
        if not await self.available(event):
            return "文学艺术当前在这个会话休息。"
        try:
            if action == "help":
                return self.help()
            if action == "ideas":
                return "随手记下的三个灵感\n" + "\n".join(
                    "· " + idea for idea in random.sample(IDEAS, 3)
                )
            if action == "surprise":
                action, kind, theme = (
                    "create",
                    random.choice(list(self.kinds) or ["story"]),
                    random.choice(IDEAS),
                )
            if action == "status":
                return await self.companion_status(event)
            if action in {"room", "room_replace"}:
                if action == "room_replace" and (not command or not reference.strip()):
                    return "要更换小屋里正在读的作品，请在私聊发 /文艺 小屋换书 编号。"
                return await self.room(
                    event,
                    reference.strip(),
                    replace=action == "room_replace",
                    command=command,
                )
            if not command and action == "delete":
                return "请让作品作者用 /文艺 删除 编号。"
            source = {}
            if action in SOURCE_ACTIONS:
                default_kind, default_theme = SOURCE_ACTIONS[action]
                theme = theme.strip() or default_theme
                peers = await self.link.peers(event.unified_msg_origin)
                source = self.link.source(peers, event, action, theme)
                kind = (
                    kind if default_kind == "story" and kind in LABELS else default_kind
                )
                action, reference = "create", ""
            if action not in {
                "create",
                "continue",
                "revise",
                "coauthor",
                "list",
                "show",
                "read",
                "export",
                "delete",
                "index",
            }:
                return self.help()
            scope = self.link.origin_scope(event)
            making = action in {"create", "continue", "revise", "coauthor"}
            voice = await self.voice(event, drafting=making)
            if making:
                work = await self.make(
                    event,
                    scope,
                    voice,
                    action,
                    kind,
                    theme.strip(),
                    reference.strip(),
                    command,
                    source=source,
                )
                if command:
                    return None
                return PICTURE_SENT if work.kind == "paint" else (
                    f"已发送 {titled(work)}，作品编号 #{work.id}。"
                )
            result = await self.archive(
                event, scope, voice, action, reference.strip(), command=command
            )
            if result == PICTURE_SENT and command:
                return None
            if result:
                return result
            return None if command else "已发送这份作品。"
        except StudioError as error:
            return str(error)
        except TimeoutError:
            return "等这份作品等得有点久，稍后再试一次吧。"
        except Exception as error:  # noqa: BLE001
            logger.warning(
                "Literary Arts could not finish %s (%s)", action, type(error).__name__
            )
            return "这次没能完成。可以查看 /文艺 作品，若已进作品簿就试试重发，也可以检查 AstrBot 日志。"

    async def make(
        self, event, scope, voice, action, kind, theme, reference, command, *, source
    ):
        previous = None
        if action in {"continue", "revise"} or reference:
            previous = self.book.find(
                scope, voice.id, reference, viewer=event.get_sender_id()
            )
            if not previous:
                raise StudioError("作品簿里找不到这一份。用 /文艺 作品 看看吧。")
            if action != "create":
                kind = previous.kind
        if action == "coauthor":
            if kind not in {"story", "novel", "poem", "play"}:
                if previous:
                    raise StudioError(
                        "共创可以轮流接故事、小说、诗或剧本。画作和音乐可以用 /文艺 改稿。"
                    )
                kind = "story"
            if not theme:
                raise StudioError(
                    "留一句你写的开头给我。比如 /文艺 共创 有人在月亮背面敲门"
                )
        if kind not in self.kinds:
            raise StudioError("这个创作类型现在没开放。输入 /文艺 查看可玩的类型。")
        if not theme and not previous:
            raise StudioError("给我一个题目吧，或者用 /文艺 盲盒 抽一份新作。")
        if not theme:
            defaults = {
                ("revise", kind): "沿用原作的调子，换一种有意思的写法",
                ("create", "paint"): "为前作画一张封面",
                ("create", "music"): "为前作谱一段主题音乐",
            }
            theme = defaults.get(
                (action, kind),
                "用前作做灵感，写一份新作" if action == "create" else "接着往下写",
            )
        pending = (scope, voice.id)
        if pending in self.drafting:
            raise StudioError("我还在写这一份。等它出来就可以继续。")
        self.drafting.add(pending)
        try:
            return await self.finish_work(
                event, scope, voice, action, kind, theme, previous, command, source
            )
        finally:
            self.drafting.discard(pending)

    async def finish_work(
        self, event, scope, voice, action, kind, theme, previous, command, source
    ):
        origin = event.unified_msg_origin
        peers = await self.link.peers(origin)
        sender = event.get_sender_id()
        with self.link.drafting(peers, origin, command=command):
            background = self.link.background(
                peers, origin, voice.id, sender, bool(event.get_group_id())
            )
            works = self.book.references(scope, voice.id, sender)
            # Index one older picture lazily. Explicit references take priority.
            legacy = previous if previous and previous.kind == "paint" else next(
                (item for item in reversed(works)
                 if item.kind == "paint" and not item.visual and item.id in self.indexing),
                None,
            )
            if not legacy and kind == "paint":
                legacy = next(
                    (item for item in reversed(works) if item.kind == "paint" and not item.visual),
                    None,
                )
            if legacy and (task := self.index_picture(origin, legacy)):
                legacy.visual = await asyncio.shield(task)
            references = candidates(works, theme, previous)
            work = await self.creator.draft(
                origin, voice, background | source, kind, theme, previous, action,
                references=references,
            )
            work.delivered = False
            fallback = False
            try:
                if kind == "paint":
                    reference = reference_image(work, previous, references, self.book.files)
                    fallback = await self.creator.media.render(work, reference=reference)
                elif kind == "music":
                    fallback = await self.creator.media.render(work)
                self.save_work(scope, voice.id, sender, work)
            except BaseException:
                self.book.discard_files(work)
                raise
            await self.show(event, work, fallback=fallback)
            self.mark_delivery(event, work.kind)
            self.confirm_work(event, work, voice, peers, command=command)
            if kind == "paint":
                self.index_picture(origin, work)

            return work

    def confirm_work(self, event, work, voice, peers, *, command):
        if self.book.confirm(work.id):
            self.link.delivered(
                peers,
                event.unified_msg_origin,
                work,
                voice,
                event.get_message_str() or "",
                command=command,
            )

    def mark_delivery(self, event, kind):
        if self.link.options.get("enabled", True):
            prior = event.get_extra("literary_arts.delivered") or {}
            kinds = list(dict.fromkeys([*prior.get("kinds", []), kind]))
            event.set_extra(
                "literary_arts.delivered", {"version": 1, "kind": kind, "kinds": kinds}
            )

    @staticmethod
    async def send_chain(event, component):
        if getattr(event, "is_stopped", lambda: False)():
            raise StudioError("这次投递已经结束，可用作品簿重发。")
        sent = await event.send(MessageChain([component]))
        if sent is False or getattr(event, "is_stopped", lambda: False)():
            raise StudioError("聊天平台这次没有确认作品送达。可用作品簿重发。")

    async def send_text(self, event, text):
        await self.send_chain(event, Plain(text))

    async def send_asset(self, event, component, path):
        try:
            await self.send_chain(event, component)
        except StudioError:
            raise
        except Exception:
            if (
                isinstance(component, File)
                or event.get_platform_name() == "wechat_native"
            ):
                raise
            await self.send_chain(event, File(name=path.name, file=str(path)))

    async def show(self, event, work, *, fallback=False):
        path = self.book.files / work.asset if work.asset else None
        if path and not path.is_file():
            raise StudioError("这份作品的附件已不在作品簿里。")
        if work.kind == "paint":
            if not path:
                raise StudioError("这份作品的附件已不在作品簿里。")
            await self.send_asset(event, Image.fromFileSystem(str(path)), path)
            return
        meta = (
            f"〔{LABELS[work.kind]} · #{work.id}"
            + (f" · {work.medium}" if work.medium else "")
            + "〕"
        )
        body = work.body
        if work.asset and work.kind == "music" and work.direction.get("lyrics"):
            lyrics = work.direction["lyrics"]
            if isinstance(lyrics, str) and lyrics.strip().lower() != "[instrumental]":
                body = (body + "\n\n" + lyrics).strip()
        aside = (
            work.aside
            if self.config.get("writing", {}).get("author_asides", True)
            else ""
        )
        formatted = "\n\n".join(
            part for part in (aside, titled(work) + "\n" + meta, body) if part
        )
        if fallback:
            formatted += "\n\n外接模型这次没出稿，先用本地工作台做了一版。"
        settings = self.config.get("library", {})
        limit = max(240, settings.get("message_chars", 1300))
        for text in chunks(formatted, limit):
            await self.send_text(event, text)
        if path:
            if (
                self.config.get("music", {}).get("delivery", "音频") == "文件"
                and event.get_platform_name() != "wechat_native"
            ):
                component = File(name=path.name, file=str(path))
            else:
                component = Record.fromFileSystem(str(path))
            await self.send_asset(event, component, path)

    async def archive(self, event, scope, voice, action, reference, *, command):
        persona_id = voice.id
        sender = event.get_sender_id()
        if action == "list":
            if reference:
                works = candidates(
                    self.book.references(scope, persona_id, sender), reference, None,
                    matches_only=True,
                )[:8]
                if not works:
                    return "没有找到这个关键词对应的已送达作品。"
            else:
                works = self.book.recent(scope, persona_id, viewer=sender)
            if not works:
                return "作品簿还是空的。丢给我一个题目，或者抽一份 /文艺 盲盒。"
            return "最近的作品\n" + "\n".join(
                f"#{work.id}  {titled(work)} · {LABELS[work.kind]}"
                + (f" · {work.medium}" if work.kind == "paint" and work.medium else "")
                + (" · " + "、".join(work.visual["names"][:3]) if work.visual.get("names") else "")
                + (" · 待重发" if not work.delivered else "")
                for work in works
            )
        if action == "delete":
            if not reference:
                return "请用 /文艺 删除 编号。"
            if self.book.remove(scope, persona_id, event.get_sender_id(), reference):
                return "这份作品已从作品簿拿掉。"
            return "找不到这份作品，或者它由同一个群里的另一位搭档发起。"
        work = self.book.find(scope, persona_id, reference, viewer=sender)
        if not work:
            return "作品簿里找不到这一份。用 /文艺 作品 看看吧。"
        if action == "index":
            if work.kind != "paint":
                return "图片识别用于画作，请指定一个绘画作品编号。"
            task = self.index_picture(event.unified_msg_origin, work)
            visual = work.visual or (await asyncio.shield(task) if task else {})
            if not visual:
                return "这幅画暂时无法识别。请检查附件和作品簿里的图片识别模型。"
            return "\n".join(filter(None, (
                titled(work), "、".join(visual["names"]), visual["appearance"], visual["style"],
            )))
        if action == "show":
            await self.show(event, work)
            self.mark_delivery(event, work.kind)
            if work.kind == "paint":
                self.index_picture(event.unified_msg_origin, work)
        elif action == "read":
            origin = event.unified_msg_origin
            peers = await self.link.peers(origin)
            with self.link.drafting(peers, origin, command=False):
                await self.read(event, work)
                self.link.mark_sent(peers)
            self.mark_delivery(event, "read")
        else:
            await self.export(event, work)
        if not work.delivered:
            peers = await self.link.peers(event.unified_msg_origin)
            self.confirm_work(event, work, voice, peers, command=command)
        return PICTURE_SENT if action == "show" and work.kind == "paint" else None

    async def export(self, event, work):
        if event.get_platform_name() == "wechat_native":
            await self.show(event, work)
            await self.send_text(
                event,
                "当前微信通道会按文字、图片或音频发回作品。原文件也保存在 AstrBot 的作品簿目录。",
            )
            return
        if work.asset:
            path = self.book.files / work.asset
            if not path.is_file():
                raise StudioError("这份作品的附件已不在作品簿里。")
            await self.send_chain(event, File(name=path.name, file=str(path)))
            return
        path = self.book.files / (work.id + ".txt")
        path.write_text(titled(work) + "\n\n" + work.body + "\n", encoding="utf-8")
        await self.send_chain(event, File(name=path.name, file=str(path)))

    async def read(self, event, work):
        if work.kind in {"music", "paint"}:
            raise StudioError("请用 /文艺 重发 播放音乐或查看画作。")
        options = self.config.get("reading", {})
        if not options.get("enabled", True):
            raise StudioError("朗读在文学艺术设置中已关闭。")
        provider_id = options.get("provider_id")
        if provider_id:
            provider = self.context.get_provider_by_id(provider_id)
        else:
            provider = await self.context.get_using_tts_provider_async(
                event.unified_msg_origin
            )
        if not callable(getattr(provider, "get_audio", None)):
            raise StudioError(
                "先在 AstrBot 添加语音合成提供商，再到文学艺术设置里选音色对应的提供商。"
            )
        for page in chunks(work.body, 600):
            async with asyncio.timeout(90):
                audio = await provider.get_audio(page)
            if not audio:
                raise StudioError("这页朗读没生成音频。请检查当前的语音合成提供商。")
            path = Path(audio)
            await self.send_asset(event, Record.fromFileSystem(str(path)), path)

    async def companion_status(self, event):
        origin = event.unified_msg_origin
        peers = await self.link.peers(origin)
        painting_options = self.config.get("painting", {})
        painting = painting_options.get("backend", "本地")
        model = painting_model(painting, painting_options)
        if model:
            painting = f"{painting}（{model}）"
        music = self.config.get("music", {}).get("backend", "本地")
        lines = ["文学艺术", f"绘画：{painting} ｜ 音乐：{music}"]
        options = self.link.options
        if not options.get("enabled", True):
            return "\n".join([*lines, "陪伴插件联动已关闭"])
        play = peers.get("play_together")
        web = getattr(play, "web", None)
        listening = bool(web and web.available and getattr(web.novel, "enabled", False))
        checks = (
            (
                "play_together",
                "直送朗读",
                options.get("play", True) and options.get("room_transfer", True),
                listening,
                "请开启陪它玩网页与小说朗读",
            ),
            (
                "play_together",
                "小屋存入作品簿",
                options.get("play", True) and options.get("room_archive", True),
                bool(web and web.available and getattr(web, "literary", None)
                     and play.config.get("link_literary_arts", True)),
                "请更新陪它玩并开启作品簿联动",
            ),
            (
                "self_amusement",
                "闲时创作",
                options.get("idle_creation", True),
                "art"
                in getattr(peers.get("self_amusement"), "config", {}).get(
                    "activities", ()
                ),
                "请勾选自娱自乐的创作活动",
            ),
            (
                "self_cognition",
                "作品记忆",
                options.get("share_cognition", True),
                callable(
                    getattr(
                        peers.get("self_cognition"), "companion_creative_work", None
                    )
                ),
                "请更新同伴插件",
            ),
            (
                "short_term_mood",
                "创作心情",
                options.get("share_mood", True),
                callable(
                    getattr(peers.get("short_term_mood"), "companion_observe", None)
                ),
                "请更新同伴插件",
            ),
            (
                "active_sticker",
                "风格参考",
                options.get("stickers", True),
                callable(
                    getattr(
                        peers.get("active_sticker"), "companion_sticker_catalog", None
                    )
                ),
                "请更新同伴插件",
            ),
        )
        for role, title, enabled, ready, reason in checks:
            peer = peers.get(role)
            if not enabled:
                status = "已关闭"
            elif not peer:
                status = "本会话未启用"
            elif role in {"self_cognition", "short_term_mood"} and not peer.config.get(
                "link_literary_arts", True
            ):
                status = "同伴侧已关闭"
            else:
                status = "已就绪" if ready else reason
            lines.append(f"{PEER_NAMES[role]} · {title}：{status}")
        if ":GroupMessage:" in origin:
            lines.append("个人小屋和闲时创作在私聊使用。")
        return "\n".join(lines)

    async def room(self, event, reference, *, replace, command):
        origin = event.unified_msg_origin
        peers = await self.link.peers(origin)
        play = peers.get("play_together")
        get_room = getattr(play, "room_link", None)
        if not self.link.options.get("play", True) or not get_room:
            return "陪它玩的小屋在此会话未启用。可以用 /文艺 朗读 把文字念出来。"
        if event.get_group_id() or ":FriendMessage:" not in origin:
            return "个人小屋的入口只能在私聊发。群里的作品可以用 /文艺 朗读 或 /文艺 导出。"
        chain = []
        if reference:
            scope = self.link.origin_scope(event)
            voice = await self.voice(event)
            sender = event.get_sender_id()
            if reference.lower() in {"最近", "latest"}:
                work = next(
                    (
                        work
                        for work in self.book.recent(scope, voice.id, -1, viewer=sender)
                        if not work.asset and work.body
                    ),
                    None,
                )
            else:
                work = self.book.find(scope, voice.id, reference, viewer=sender)
            if not work:
                return "作品簿里没有找到这份文字作品。用 /文艺 作品 查看可选编号。"
            if work.asset or not work.body:
                return "小屋支持朗读文字作品。画作和音乐可以用 /文艺 重发。"
            if not self.link.options.get("room_transfer", True):
                return "作品直送已关闭。可以发 /文艺 小屋 打开入口，再自行粘贴正文。"
            chain = self.book.reading_chain(scope, voice.id, work, viewer=sender)
        key = ("room", chain[-1].id if chain else "", replace)
        receipt = await self.once(
            event, key, lambda: self.deliver_room(event, play, get_room, chain, replace)
        )
        return None if command and receipt.startswith("已") else receipt

    async def deliver_room(self, event, play, get_room, chain, replace):
        try:
            url = await get_room(event)
        except Exception:  # noqa: BLE001
            return "小屋入口暂时拿不到。请检查陪它玩的网页服务设置。"
        message = "进小屋后打开「小说朗读」，可以粘贴想听的正文。"
        if chain:
            try:
                result = await transfer(play, url, chain, replace=replace)
            except (aiohttp.ClientError, TimeoutError, ValueError):
                return "小屋暂时接不到作品，稍后重试，或者用 /文艺 朗读 在聊天里听。"
            title = titled(chain[-1])
            if result.already_present:
                message = f"{title}已经在小屋。打开「小说朗读」可接着听或选章节。"
            elif result.added > 1:
                message = f"{title}已和前面的 {result.added - 1} 章一起送到小屋。打开「小说朗读」就能听。"
            else:
                message = f"{title}已放进小屋。打开「小说朗读」就能听。"
        await self.send_text(event, message + "\n" + url)
        self.mark_delivery(event, "room")
        return "已把小屋的个人入口直接发给用户。"
