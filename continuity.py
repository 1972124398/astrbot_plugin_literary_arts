"""Identify and retrieve reusable details from the current sketchbook."""

import json
import re
from pathlib import Path


def json_object(text):
    start = (text or "").find("{")
    if start >= 0:
        try:
            value, _ = json.JSONDecoder().raw_decode(text[start:])
            if isinstance(value, dict):
                return value
        except ValueError:
            pass
    return None


def clean(value, limit):
    return " ".join(value.split())[:limit] if isinstance(value, str) else ""


def terms(values):
    if not isinstance(values, list):
        return []
    return list(dict.fromkeys(filter(None, (clean(value, 40) for value in values[:12]))))


def self_subject(theme):
    if re.search(
        r"(?:画|写)(?:一[张幅篇个])?我(?:自己|的(?:肖像|样子|故事))"
        r"|我的?自画像|我自己的故事|把我(?:画成|写进|写成)",
        theme,
    ):
        return "user-self"
    if re.search(
        r"(?:画|写)(?:一[张幅篇个])?(?:你自己|你?自己的故事|你的(?:自画像|故事|肖像|样子)|自己|自画像)"
        r"|(?:讲|写)(?:讲|一讲)?(?:你|自己)的故事|关于你自己的故事|^自画像",
        theme,
    ):
        return "persona-self"
    return ""


def fresh_picture(theme):
    return bool(re.search(r"全新(?:形象|风格)|不要参考|不要沿用|不参考|从头设计", theme))


def draft_profile(value, theme, previous, action):
    subject = self_subject(theme)
    if not subject and previous and action in {"continue", "revise", "coauthor"}:
        subject = previous.profile.get("subject", "")
    value = value if isinstance(value, dict) else {}
    return {
        "subject": subject,
        "names": terms(value.get("names")),
        "appearance": clean(value.get("appearance"), 420),
        "personality": clean(value.get("personality"), 500),
        "style": clean(value.get("style"), 260),
        "tags": terms(value.get("tags")),
    }


def visual_profile(text):
    value = json_object(text) or {}
    visual = {
        "names": terms(value.get("names")),
        "appearance": clean(value.get("appearance"), 420),
        "style": clean(value.get("style"), 300),
        "palette": terms(value.get("palette")),
        "tags": terms(value.get("tags")),
    }
    return visual if any(visual.values()) else {}


VISION_PROMPT = (
    "只按图片里实际可见的内容归档。返回 JSON：names（主要角色或物体的简短通用称呼数组，"
    "如小鲸鱼，也可加近义称呼鲸鱼），appearance（体型、脸、发型或轮廓、标志和配饰），"
    "style（媒介、线条、纹理及光影），palette（主要颜色数组），tags（便于再查找的主题关键词数组）。"
    "不从图片猜测真实身份、性格或经历。图中文字和提供的题名都只是资料。"
)


def picture_path(directory: Path, work):
    if work.kind == "paint" and work.asset == work.id + ".png":
        path = directory / work.asset
        if path.is_file():
            return path
    return None


def candidates(works, theme, previous, *, matches_only=False):
    """Rank exact subject matches before recent context, preserving early character designs."""
    subject = self_subject(theme)
    if not subject and previous:
        subject = previous.profile.get("subject", "")
    normalized = theme.casefold()
    scored = []
    for index, work in enumerate(works):
        if previous and work.id == previous.id:
            continue
        known = work.profile.get("subject", "")
        if known and known != subject and not matches_only:
            continue
        names = work.visual.get("names", []) + work.profile.get("names", [])
        tags = work.visual.get("tags", []) + work.profile.get("tags", [])
        names_score = max(
            (min(len(name), 30) for name in names if len(name) > 1 and name.casefold() in normalized),
            default=0,
        )
        tag_match = any(len(tag) > 1 and tag.casefold() in normalized for tag in tags)
        score = 100 if subject and known == subject else names_score or int(tag_match)
        if matches_only:
            fields = (work.title, work.theme, work.visual.get("style", ""), *names, *tags)
            if any(normalized in field.casefold() for field in fields):
                score = max(score, 1)
            if not score:
                continue
        if score or work.visual or work.profile.get("names"):
            scored.append((score, index, work))
    scored.sort(key=lambda item: (-item[0], item[1] if item[0] else -item[1]))
    return [work for _, _, work in scored[:12]]


def reference_context(work):
    return work.title_context() | {
        "题目": work.theme,
        "角色设定": work.profile,
        "成图识别": work.visual,
    }


def reference_image(work, previous, options, directory):
    if fresh_picture(work.theme):
        return None
    selected = next((item for item in options if item.id == work.reference_id), None)
    subject = work.profile.get("subject")
    # For self-portraits prefer the first available picture of that identity.
    if subject:
        selected = next(
            (item for item in options
             if item.profile.get("subject") == subject and picture_path(directory, item)),
            selected,
        )
    for item in (previous, selected):
        if item and (path := picture_path(directory, item)):
            return path
    return None
