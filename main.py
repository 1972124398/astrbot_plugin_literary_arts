from __future__ import annotations

import asyncio
import json
import random
import re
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
from .creation import Creator, resolve_voice
from .media import Media, StudioError
from .prompts import ALIASES, IDEAS, LABELS
from .reading_room import transfer
from .works import Sketchbook

TOOL = "literary_arts_studio"
ACTION = {
    "续写": "continue",
    "改稿": "revise",
    "共创": "coauthor",
    "作品": "list",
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

    async def available(self, event):
        if not self.config.get("enabled", True) or not genuine_message(event):
            return False
        origin = event.unified_msg_origin
        allowed = self.context.get_config(umo=origin).get("plugin_set", ["*"])
        star = self.context.get_registered_star(NAME)
        return any(
            name in allowed for name in ("*", NAME, getattr(star, "plugin_id", None))
        ) and await SessionPluginManager.is_plugin_enabled_for_session(origin, NAME)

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
        elif action in {"show", "read", "export", "delete", "room", "room_replace"}:
            reference, text = text, ""
        result = await self.run(event, action, kind, text, reference, command=True)
        if result:
            yield event.plain_result(result)

    @filter.on_llm_request(priority=-300)
    async def guide(self, event: AstrMessageEvent, request):
        tools = request.func_tool
        if not tools or not tools.get_tool(TOOL):
            return
        if not self.config.get("natural", True) or not await self.available(event):
            tools.remove_tool(TOOL)
            return
        marker = "<literary_arts>"
        parts = request.extra_user_content_parts
        if parts is None:
            parts = request.extra_user_content_parts = []
        if any(str(getattr(part, "text", "")).startswith(marker) for part in parts):
            return
        labels = "、".join(self.kinds.values()) or "暂无"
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
                    self.link.origin_scope(event), persona_id or "default", 8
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
                text=marker + "\n"
                f"用户明确想动手创作、改稿或回看作品时，可以使用 {TOOL}，当前新作类型：{labels}。"
                "工具会把作品本身发给对方。看到发送成功回执，接话时无需复述正文或再发一遍附件。"
                "普通的作品讨论、引用他人文字、内部报告继续照常聊天。"
                + recent_hint
                + "\n</literary_arts>"
            ).mark_as_temp()
        )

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

        用户表达想创作或回看作品时使用。作品发送成功后，按回执简短自然接话即可。

        Args:
            action(string): create 新作、continue 续写、revise 改稿、coauthor 共创、list 作品、show 重发、read 朗读、export 导出、ideas 灵感、surprise 盲盒、room 把指定文字作品送到自己私聊的小屋、adapt_game 改编用户自己的接龙、adapt_listening 续写刚听的片段、sticker_paint 参考表情包风格绘画。
            kind(string): 新作类型，poem、story、novel、paint、music、lyrics、play 或 letter。续写和改稿自动沿用前作类型。
            theme(string): 用户的题目、要求，或由对方先写的一棒。
            reference(string): 可选作品编号。参考本轮的作品列表挑选。如果要将作品交给小屋朗读，请传入对应编号；知道是最近的文字作品时可用“最近”。
        """
        if not self.config.get("natural", True):
            return "当前已关闭自然对话创作，可以使用 /文艺 命令。"
        key = (action, kind, theme, reference)
        sent = event.get_extra("literary_arts.sent") or {}
        if key in sent:
            return sent[key]
        result = await self.run(
            event, action, ALIASES.get(kind, kind), theme, reference, command=False
        )
        if not result:
            result = "作品已经直接发给用户。"
        if result.startswith("已"):
            sent[key] = result
            event.set_extra("literary_arts.sent", sent)
        return result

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
                return (
                    None if command else f"已发送 {titled(work)}，作品编号 #{work.id}。"
                )
            result = await self.archive(
                event, scope, voice.id, action, reference.strip()
            )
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
            previous = self.book.find(scope, voice.id, reference)
            if not previous:
                raise StudioError("作品簿里找不到这一份。用 /文艺 作品 看看吧。")
            if action != "create":
                kind = previous.kind
        if action == "coauthor":
            if kind not in {"story", "novel", "poem", "play"}:
                kind = "story" if not previous else previous.kind
            if not theme:
                raise StudioError(
                    "留一句你写的开头给我。比如 /文艺 共创 有人在月亮背面敲门"
                )
        if kind not in self.kinds:
            raise StudioError("这个创作类型现在没开放。输入 /文艺 查看可玩的类型。")
        if not theme and not previous:
            raise StudioError("给我一个题目吧，或者用 /文艺 盲盒 抽一份新作。")
        theme = theme or (
            "沿用原作的调子，换一种有意思的写法" if action == "revise" else "接着往下写"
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
            work = await self.creator.draft(
                origin, voice, background | source, kind, theme, previous, action
            )
            fallback = False
            try:
                if kind in {"paint", "music"}:
                    fallback = await self.creator.media.render(work)
                keep = self.config.get("library", {}).get("keep", 60)
                self.book.save(scope, voice.id, sender, work, keep)
            except BaseException:
                self.book.discard_files(work)
                raise
            await self.show(event, work, fallback=fallback)
            self.link.delivered(
                peers, origin, work, voice.prompt, theme, command=command
            )
            return work

    async def send_text(self, event, text):
        await event.send(MessageChain([Plain(text)]))

    async def send_asset(self, event, component, path):
        try:
            await event.send(MessageChain([component]))
        except Exception:
            if (
                isinstance(component, File)
                or event.get_platform_name() == "wechat_native"
            ):
                raise
            await event.send(MessageChain([File(name=path.name, file=str(path))]))

    async def show(self, event, work, *, fallback=False):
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
        if work.asset:
            path = self.book.files / work.asset
            if not path.is_file():
                raise StudioError("这份作品的附件已不在作品簿里。")
            if work.kind == "paint":
                component = Image.fromFileSystem(str(path))
            elif (
                self.config.get("music", {}).get("delivery", "音频") == "文件"
                and event.get_platform_name() != "wechat_native"
            ):
                component = File(name=path.name, file=str(path))
            else:
                component = Record.fromFileSystem(str(path))
            await self.send_asset(event, component, path)

    async def archive(self, event, scope, persona_id, action, reference):
        if action == "list":
            works = self.book.recent(scope, persona_id)
            if not works:
                return "作品簿还是空的。丢给我一个题目，或者抽一份 /文艺 盲盒。"
            return "最近的作品\n" + "\n".join(
                f"#{work.id}  {titled(work)} · {LABELS[work.kind]}" for work in works
            )
        if action == "delete":
            if not reference:
                return "请用 /文艺 删除 编号。"
            if self.book.remove(scope, persona_id, event.get_sender_id(), reference):
                return "这份作品已从作品簿拿掉。"
            return "找不到这份作品，或者它由同一个群里的另一位搭档发起。"
        work = self.book.find(scope, persona_id, reference)
        if not work:
            return "作品簿里找不到这一份。用 /文艺 作品 看看吧。"
        if action == "show":
            await self.show(event, work)
        elif action == "read":
            origin = event.unified_msg_origin
            peers = await self.link.peers(origin)
            with self.link.drafting(peers, origin, command=False):
                await self.read(event, work)
                self.link.mark_sent(peers)
        else:
            await self.export(event, work)
        return None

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
            await event.send(MessageChain([File(name=path.name, file=str(path))]))
            return
        path = self.book.files / (work.id + ".txt")
        path.write_text(titled(work) + "\n\n" + work.body + "\n", encoding="utf-8")
        await event.send(MessageChain([File(name=path.name, file=str(path))]))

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
        peers = await self.link.peers(event.unified_msg_origin)
        painting = self.config.get("painting", {}).get("backend", "本地")
        music = self.config.get("music", {}).get("backend", "本地")
        linked = "、".join(PEER_NAMES[role] for role in peers) or "暂无"
        base = f"文学艺术\n绘画：{painting}\n音乐：{music}\n当前会话可用的陪伴插件：{linked}"
        play = peers.get("play_together")
        if play and self.link.options.get("play", True):
            web = getattr(play, "web", None)
            if web:
                ready = web.available and getattr(
                    getattr(web, "novel", None), "enabled", False
                )
                base += "\n小屋小说朗读：" + (
                    "已连接" if ready else "请在陪它玩开启网页与小说朗读"
                )
        return base

    async def room(self, event, reference, *, replace, command):
        origin = event.unified_msg_origin
        peers = await self.link.peers(origin)
        play = peers.get("play_together")
        get_room = getattr(play, "room_link", None)
        if not self.link.options.get("play", True) or not get_room:
            return "陪它玩的小屋在此会话未启用。可以用 /文艺 朗读 把文字念出来。"
        if event.get_group_id() or ":GroupMessage:" in origin:
            return "个人小屋的入口只能在私聊发。群里的作品可以用 /文艺 朗读 或 /文艺 导出。"
        chain = []
        if reference:
            scope = self.link.origin_scope(event)
            voice = await self.voice(event)
            if reference.lower() in {"最近", "latest"}:
                work = next(
                    (
                        work
                        for work in self.book.recent(scope, voice.id, -1)
                        if not work.asset and work.body
                    ),
                    None,
                )
            else:
                work = self.book.find(scope, voice.id, reference)
            if not work:
                return "作品簿里没有找到这份文字作品。用 /文艺 作品 查看可选编号。"
            if work.asset or not work.body:
                return "小屋支持朗读文字作品。画作和音乐可以用 /文艺 重发。"
            if not self.link.options.get("room_transfer", True):
                return "作品直送已关闭。可以发 /文艺 小屋 打开入口，再自行粘贴正文。"
            chain = self.book.reading_chain(scope, voice.id, work)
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
        return None if command else "已把小屋的个人入口直接发给用户。"
