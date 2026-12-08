"""Turn one theme into a work, with optional continuity and media."""

import asyncio
import json
from dataclasses import dataclass
from uuid import uuid4

from .continuity import (
    VISION_PROMPT,
    draft_profile,
    json_object,
    reference_context,
    visual_profile,
)
from .media import StudioError
from .prompts import DIRECTIONS, LABELS, SYSTEM
from .works import Work


@dataclass
class Voice:
    id: str
    prompt: str
    recent: list


def chat_excerpt(conversation):
    history = getattr(conversation, "history", None) or []
    if isinstance(history, str):
        try:
            history = json.loads(history)
        except ValueError:
            return []
    if not isinstance(history, list):
        return []
    selected = []
    in_task = False
    for item in history:
        if not isinstance(item, dict) or item.get("role") not in {"user", "assistant"}:
            continue
        content = item.get("content", "")
        if isinstance(content, list):
            content = " ".join(
                part["text"]
                for part in content
                if isinstance(part, dict)
                and part.get("type") == "text"
                and isinstance(part.get("text"), str)
                and not part.get("_no_save")
            )
        if not isinstance(content, str):
            content = ""
        if item["role"] == "user":
            in_task = any(
                marker in content
                for marker in (
                    "<codex_task_event>",
                    "【Codex 桥接后台事件",
                    "<astrbot_task_provenance>",
                )
            )
        if not in_task and content.strip():
            selected.append({"role": item["role"], "content": content[:650]})
    return selected[-6:]


async def resolve_voice(context, event, use_history):
    origin = event.unified_msg_origin
    manager = context.conversation_manager
    cid = await manager.get_curr_conversation_id(origin)
    conversation = await manager.get_conversation(origin, cid) if cid else None
    (
        persona_id,
        persona,
        _,
        special,
    ) = await context.persona_manager.resolve_selected_persona(
        umo=origin,
        conversation_persona_id=getattr(conversation, "persona_id", None),
        platform_name=event.get_platform_name(),
        provider_settings=context.get_config(umo=origin).get("provider_settings", {}),
    )
    prompt = str(persona.get("prompt", "")) if persona else ""
    if special and event.get_extra("enable_default_system_prompt") is not False:
        from astrbot.core.astr_main_agent_resources import (
            CHATUI_SPECIAL_DEFAULT_PERSONA_PROMPT,
        )

        prompt = CHATUI_SPECIAL_DEFAULT_PERSONA_PROMPT
    return Voice(
        str(persona_id or "default"),
        prompt,
        chat_excerpt(conversation) if use_history else [],
    )


def parse_work(text, kind, theme, previous, action):
    decoded = json_object(text)
    parsed = decoded or {}

    def field(key):
        value = parsed.get(key)
        return value.strip() if isinstance(value, str) else ""

    media = kind in {"paint", "music"}
    body = field("body") if decoded is not None else text.strip()
    if not body and not media:
        raise StudioError("这次只有空稿，换个写法再试一次吧。")
    direction = parsed.get("direction")
    chapter = 0
    if kind == "novel":
        chapter = (
            previous.chapter + (action != "revise")
            if previous and action != "create"
            else 1
        )
    title = field("title") or theme.splitlines()[0][:40]
    if previous and kind == "novel" and action != "create":
        title = previous.title
    return Work(
        uuid4().hex[:10],
        kind,
        " ".join(title.split())[:80],
        body,
        field("aside")[:350],
        field("summary")[:3200] or body[-2200:],
        field("brief") or f"{theme}\n{body}".strip(),
        previous.id if previous else "",
        chapter,
        direction=direction if isinstance(direction, dict) else {},
        theme=theme[:650],
        profile=draft_profile(parsed.get("profile"), theme, previous, action),
        reference_id=field("reference_id")[:10],
    )


class Creator:
    def __init__(self, context, config, media):
        self.context, self.config, self.media = context, config, media

    async def recognize(self, origin, work, path):
        provider_id = self.config.get("library", {}).get("vision_provider_id") or (
            await self.context.get_current_chat_provider_id(origin)
        )
        if not provider_id:
            return {}
        provider = self.context.get_provider_by_id(provider_id)
        modalities = getattr(provider, "provider_config", {}).get("modalities")
        if modalities and "image" not in modalities:
            return {}
        async with asyncio.timeout(25):
            result = await self.context.llm_generate(
                chat_provider_id=provider_id,
                system_prompt=VISION_PROMPT,
                prompt=json.dumps({"作品题名": work.title}, ensure_ascii=False),
                image_urls=[str(path)],
            )
        return visual_profile(getattr(result, "completion_text", ""))

    async def draft(
        self,
        origin,
        voice,
        background,
        kind,
        theme,
        previous,
        action,
        *,
        length_override=None,
        references=(),
    ):
        settings = self.config.get("writing", {})
        provider_id = settings.get(
            "provider_id"
        ) or await self.context.get_current_chat_provider_id(origin)
        if not provider_id:
            raise StudioError(
                "先在 AstrBot 配好一个聊天模型，或者在文学艺术设置选择创作模型。"
            )
        default_size = {
            "poem": "按所选诗体自然收束",
            "novel": "约 800 到 1200 字",
            "story": "约 400 到 700 字",
        }.get(kind, "以适合本次作品为准")
        if action == "coauthor":
            default_size = "只接一小段，大约 1 到 3 句话，给对方留下一棒"
        data = {
            "操作": {
                "create": "新作",
                "continue": "续写或发展",
                "revise": "改稿",
                "coauthor": "你一段我一段",
            }[action],
            "类型": LABELS[kind],
            "主题或改动": theme,
            "篇幅": length_override
            or (
                default_size
                if action == "coauthor"
                else (settings.get("length") or default_size)
            ),
            "语言偏好": settings.get("language") or "跟随用户，尊重题目明示的语言",
            "额外创作偏好": settings.get("style", ""),
            "最近对话": voice.recent,
            "可用的生活灵感": background,
        }
        if previous:
            data["前作"] = previous.continuity()
        if references:
            data["存档参考候选"] = [reference_context(work) for work in references]
        system = SYSTEM + "\n" + DIRECTIONS[kind]
        if voice.prompt:
            system += "\n创作者沿用的人格设定：\n" + voice.prompt
        async with asyncio.timeout(max(5, settings.get("timeout_seconds", 90))):
            result = await self.context.llm_generate(
                chat_provider_id=provider_id,
                system_prompt=system,
                prompt=json.dumps(data, ensure_ascii=False),
            )
        raw = getattr(result, "completion_text", "") or ""
        if not raw.strip():
            raise StudioError("这次没收到作品。再试一次，或在设置里选个创作模型吧。")
        work = parse_work(raw, kind, theme, previous, action)
        if not any(item.id == work.reference_id for item in references):
            work.reference_id = ""
        return work
