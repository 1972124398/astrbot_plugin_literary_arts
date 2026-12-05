"""Transfer written works through Play Together's existing authenticated novel API."""

from dataclasses import dataclass
from urllib.parse import urlsplit

import aiohttp

from .media import StudioError

NOVEL_PATH = "/api/games/chat/novel"


@dataclass(frozen=True)
class Handoff:
    url: str
    added: int = 0
    already_present: bool = False


def novel_endpoint(play, room_url):
    public = urlsplit(room_url)
    if (
        public.scheme not in {"http", "https"}
        or not public.hostname
        or not public.fragment
    ):
        raise StudioError("小屋没有返回可用的个人入口。")
    service = getattr(play, "web", None)
    local = urlsplit(getattr(getattr(service, "site", None), "name", ""))
    if local.hostname:
        host = {"0.0.0.0": "127.0.0.1", "::": "::1"}.get(local.hostname, local.hostname)
        addresses = getattr(getattr(service, "runner", None), "addresses", [])
        port = local.port or next(
            (entry[1] for entry in addresses if isinstance(entry, tuple)), None
        )
        authority = f"[{host}]" if ":" in host else host
        if port:
            authority += f":{port}"
        return f"{local.scheme}://{authority}{NOVEL_PATH}", public.fragment
    path = public.path.rstrip("/") + NOVEL_PATH
    return f"{public.scheme}://{public.netloc}{path}", public.fragment


def chapter_id(work):
    return "literary-arts-" + work.id


def imported_id(identifier, work):
    expected = chapter_id(work)
    return identifier == expected or identifier.startswith(expected + "-")


def transfer_plan(book, works, replace):
    """Preserve a reader's existing book unless they explicitly ask to switch."""
    if not book:
        return works, None, "paste"
    latest = book["latest_id"]
    chapters = [entry["id"] for entry in book["chapters"]]
    if any(imported_id(identifier, works[-1]) for identifier in chapters):
        return [], latest, "append"
    if not book.get("serial") and chapters and chapters[-1] == latest:
        for index, work in enumerate(works[:-1]):
            if imported_id(latest, work) and all(
                imported_id(identifier, ancestor)
                for identifier, ancestor in zip(
                    reversed(chapters), reversed(works[: index + 1])
                )
            ):
                return works[index + 1 :], latest, "append"
    if replace:
        return works, latest, "paste"
    raise StudioError(
        "小屋正在读另一篇，或者读的是这篇的另一个版本。原进度还在。"
        "可以在私聊发 /文艺 小屋换书 " + works[-1].id + "，或用 /文艺 朗读 在聊天里听。"
    )


async def novel_request(session, method, endpoint, **kwargs):
    async with session.request(
        method, endpoint, allow_redirects=False, **kwargs
    ) as response:
        if response.status in (404, 405):
            raise StudioError(
                "当前小屋没有开放小说接口。也可以发 /文艺 朗读 在聊天里听。"
            )
        if response.status == 403:
            raise StudioError(
                "小屋的小说朗读暂未开放。请检查「陪它玩」的小说朗读设置。"
            )
        if response.status == 409:
            raise StudioError(
                "小屋的阅读状态刚有变化。当前进度已保留，重新发一次导入命令即可。"
            )
        if response.status != 200:
            raise StudioError(
                f"小屋这次没接到作品（HTTP {response.status}），请重新试一次。"
            )
        result = await response.json()
        if not isinstance(result, dict) or "book" not in result:
            raise StudioError("小屋没有返回可用的阅读状态。")
        return result["book"]


async def transfer(play, room_url, works, *, replace=False):
    if any(not work.body.strip() or work.asset for work in works):
        raise StudioError("小屋支持朗读文字作品。画作和音乐可以用 /文艺 重发。")
    endpoint, token = novel_endpoint(play, room_url)
    async with aiohttp.ClientSession(
        cookies={"play_room": token}, timeout=aiohttp.ClientTimeout(total=15)
    ) as session:
        book = await novel_request(session, "GET", endpoint)
        pending, latest, action = transfer_plan(book, works, replace)
        if any(len(work.body) > 6000 for work in pending):
            raise StudioError(
                "小屋每章最多接收 6000 字。这次可以用 /文艺 朗读 或 /文艺 导出。"
            )
        for work in pending:
            identifier = chapter_id(work)
            if (
                action == "paste"
                and book
                and any(entry["id"] == identifier for entry in book["chapters"])
            ):
                # The destination deduplicates against the current book, including earlier chapters.
                identifier += "-" + pending[-1].id
            title = (
                f"第 {work.chapter} 章"
                if work.chapter > 1 and action == "append"
                else work.title
            )
            book = await novel_request(
                session,
                "POST",
                endpoint,
                json={
                    "action": action,
                    "id": identifier,
                    "book": latest,
                    "title": title,
                    "text": work.body,
                },
            )
            latest = book["latest_id"]
            action = "append"
    return Handoff(room_url, len(pending), not pending)
