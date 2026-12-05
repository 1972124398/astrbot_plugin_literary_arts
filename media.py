"""Optional media backends. Their network calls never receive chat history."""

import asyncio
import base64
import json
from pathlib import Path
from urllib.parse import urlparse

import aiohttp

from .studio import paint, save_image, synthesize


class StudioError(Exception):
    """A short problem that can be shown in chat."""


async def request_json(session, url, payload, *, headers=None, auth=None):
    async with session.post(url, json=payload, headers=headers, auth=auth) as response:
        if response.status >= 400:
            raise StudioError(f"媒体服务返回 HTTP {response.status}。")
        return await response.json(content_type=None)


async def download(session, url, *, headers=None):
    async with session.get(url, headers=headers) as response:
        if response.status >= 400:
            raise StudioError(f"下载媒体时收到 HTTP {response.status}。")
        return await response.read()


def auth_header(key):
    return {"Authorization": f"Bearer {key}"} if key else {}


IMAGE_SIZES = {
    "方形": ("1024x1024", 1024, 1024),
    "横幅": ("1536x1024", 1152, 768),
    "竖幅": ("1024x1536", 768, 1152),
}


async def write_rendered(path, render, *args):
    # Let the rendering thread finish before removing a cancelled attachment.
    worker = asyncio.create_task(asyncio.to_thread(render, *args))
    try:
        await asyncio.shield(worker)
    except asyncio.CancelledError:
        await asyncio.gather(worker, return_exceptions=True)
        path.unlink(missing_ok=True)
        raise


class Media:
    def __init__(self, config, directory: Path):
        self.config = config
        self.directory = directory

    async def render(self, work):
        is_picture = work.kind == "paint"
        options = self.config.get("painting" if is_picture else "music", {})
        mode = options.get("backend", "本地")
        extension = ".png" if is_picture else ".wav"
        path = self.directory / (work.id + extension)
        fallback = False
        if mode != "本地":
            try:
                await self.remote(work, path, mode, options)
            except (
                StudioError,
                aiohttp.ClientError,
                TimeoutError,
                OSError,
                ValueError,
                TypeError,
                AttributeError,
                KeyError,
                IndexError,
            ) as error:
                path.unlink(missing_ok=True)
                if not options.get("fallback", True):
                    if isinstance(error, StudioError):
                        raise
                    raise StudioError(
                        "媒体服务没有返回可用的作品，请检查地址、密钥和模型。"
                    ) from error
                fallback = True
            else:
                work.medium = mode
        if mode == "本地" or fallback:
            if is_picture:
                await write_rendered(
                    path, paint, path, work.direction, options.get("shape", "方形")
                )
                work.medium = "本地插画"
            else:
                await write_rendered(
                    path,
                    synthesize,
                    path,
                    work.direction,
                    max(4, min(60, options.get("local_seconds", 16))),
                )
                work.medium = "本地器乐"
        work.asset = path.name
        return fallback

    async def remote(self, work, path, mode, options):
        base = options.get("base_url", "").strip().rstrip("/")
        if urlparse(base).scheme not in ("http", "https"):
            raise StudioError("请在插件设置填写媒体服务的 HTTP 地址。")
        timeout = options.get("timeout_seconds", 180)
        async with asyncio.timeout(max(5, timeout)):
            async with aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=None, sock_connect=15)
            ) as session:
                if work.kind == "paint":
                    raw = await self.image(session, base, mode, options, work.brief)
                    await write_rendered(path, save_image, path, raw)
                else:
                    raw = await self.music(session, base, options, work)
                    if len(raw) < 44 or raw[:4] != b"RIFF" or raw[8:12] != b"WAVE":
                        raise StudioError("ACE-Step 没有返回 WAV 音频。")
                    await write_rendered(path, path.write_bytes, raw)

    async def image(self, session, base, mode, options, brief):
        size, width, height = IMAGE_SIZES.get(options.get("shape"), IMAGE_SIZES["方形"])
        key = options.get("api_key", "").strip()
        if mode == "Stable Diffusion WebUI":
            if ":" in key:
                user, _, password = key.partition(":")
                auth = aiohttp.BasicAuth(user, password)
            else:
                auth = None
            result = await request_json(
                session,
                base + "/sdapi/v1/txt2img",
                {
                    "prompt": brief,
                    "negative_prompt": options.get("negative_prompt", ""),
                    "steps": options.get("steps", 24),
                    "width": width,
                    "height": height,
                },
                auth=auth,
            )
            return base64.b64decode(result["images"][0].rsplit(",", 1)[-1])
        if mode != "OpenAI 兼容":
            raise StudioError("请选择可用的绘画后端。")
        model = options.get("model", "").strip() or "gpt-image-1"
        result = await request_json(
            session,
            base + "/images/generations",
            {"prompt": brief, "model": model, "size": size, "n": 1},
            headers=auth_header(key),
        )
        image = result["data"][0]
        if image.get("b64_json"):
            return base64.b64decode(image["b64_json"])
        return await download(session, image["url"])

    async def music(self, session, base, options, work):
        headers = auth_header(options.get("api_key", "").strip())
        payload = {
            "prompt": work.brief,
            "lyrics": work.direction.get("lyrics") or "[Instrumental]",
            "audio_format": "wav",
            "audio_duration": options.get("remote_seconds", 30),
            "thinking": options.get("thinking", False),
            "vocal_language": work.direction.get("vocal_language") or "zh",
        }
        if options.get("model"):
            payload["model"] = options["model"]
        result = await request_json(
            session, base + "/release_task", payload, headers=headers
        )
        task_id = result["data"]["task_id"]
        while True:
            result = await request_json(
                session,
                base + "/query_result",
                {"task_id_list": [task_id]},
                headers=headers,
            )
            for task in result.get("data") or []:
                if task.get("task_id") != task_id:
                    continue
                status = str(task.get("status"))
                if status == "2":
                    raise StudioError("ACE-Step 作曲任务失败了。")
                if status == "1":
                    tracks = task["result"]
                    if isinstance(tracks, str):
                        tracks = json.loads(tracks)
                    url = urlparse(tracks[0]["file"])
                    if url.path != "/v1/audio":
                        raise StudioError("ACE-Step 未提供可下载的音频地址。")
                    return await download(
                        session, base + url.path + "?" + url.query, headers=headers
                    )
            await asyncio.sleep(2)
