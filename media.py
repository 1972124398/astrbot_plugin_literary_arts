"""Optional media backends. Their network calls never receive chat history."""

import asyncio
import base64
import json
import os
from io import BytesIO
from pathlib import Path
from urllib.parse import urlparse

import aiohttp
from PIL import Image

from .studio import paint, save_image, synthesize


class StudioError(Exception):
    """A short problem that can be shown in chat."""


class MediaHTTPError(StudioError):
    def __init__(self, service, status):
        super().__init__(f"{service}返回 HTTP {status}。")
        self.status = status


async def request_json(
    session, url, payload, *, headers=None, auth=None, service="媒体服务"
):
    async with session.post(url, json=payload, headers=headers, auth=auth) as response:
        if response.status >= 400:
            raise MediaHTTPError(service, response.status)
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
BAILIAN = "阿里云百炼"
BAILIAN_BASE_URL = "https://dashscope.aliyuncs.com"
BAILIAN_IMAGE_PATH = "/api/v1/services/aigc/multimodal-generation/generation"
TOKEN_PLAN_HOSTS = {
    "token-plan.cn-beijing.maas.aliyuncs.com",
    "token-plan.ap-southeast-1.maas.aliyuncs.com",
}
BAILIAN_REFERENCE_MODELS = {
    "wan2.7-image", "wan2.7-image-pro", "qwen-image-3.0", "qwen-image-3.0-pro",
    "qwen-image-2.0", "qwen-image-2.0-pro",
}


def encode_reference(path):
    with Image.open(path) as original, BytesIO() as buffer:
        original.thumbnail((1200, 1200))
        original.convert("RGB").save(buffer, "JPEG", quality=90)
        return "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")


def painting_model(mode, options):
    if mode == BAILIAN:
        return options.get("bailian_model", "").strip() or "wan2.7-image"
    if mode == "OpenAI 兼容":
        return options.get("model", "").strip() or "gpt-image-1"
    return ""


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

    async def render(self, work, *, reference=None):
        is_picture = work.kind == "paint"
        options = self.config.get("painting" if is_picture else "music", {})
        mode = options.get("backend", "本地")
        extension = ".png" if is_picture else ".wav"
        path = self.directory / (work.id + extension)
        fallback = False
        if mode != "本地":
            try:
                await self.remote(work, path, mode, options, reference=reference)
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

    async def remote(self, work, path, mode, options, *, reference=None):
        is_bailian = work.kind == "paint" and mode == BAILIAN
        base_key = "bailian_base_url" if is_bailian else "base_url"
        base = options.get(base_key, "").strip().rstrip("/")
        if is_bailian and not base:
            base = BAILIAN_BASE_URL
        address = urlparse(base)
        if address.scheme not in ("http", "https") or not address.hostname:
            raise StudioError("请在插件设置填写媒体服务的 HTTP 地址。")
        timeout = options.get("timeout_seconds", 180)
        async with asyncio.timeout(max(5, timeout)):
            async with aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=None, sock_connect=15)
            ) as session:
                if work.kind == "paint":
                    raw = await self.image(
                        session, base, mode, options, work.brief, reference=reference
                    )
                    await write_rendered(path, save_image, path, raw)
                else:
                    raw = await self.music(session, base, options, work)
                    if len(raw) < 44 or raw[:4] != b"RIFF" or raw[8:12] != b"WAVE":
                        raise StudioError("ACE-Step 没有返回 WAV 音频。")
                    await write_rendered(path, path.write_bytes, raw)

    async def image(self, session, base, mode, options, brief, *, reference=None):
        size, width, height = IMAGE_SIZES.get(options.get("shape"), IMAGE_SIZES["方形"])
        if mode == BAILIAN:
            if reference and painting_model(mode, options) in BAILIAN_REFERENCE_MODELS:
                try:
                    return await self.bailian_image(
                        session, base, options, brief, size, reference=reference
                    )
                except OSError:
                    pass  # The reference file may have been removed during rendering.
                except MediaHTTPError as error:
                    if error.status not in {400, 422}:
                        raise
            return await self.bailian_image(session, base, options, brief, size)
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
        result = await request_json(
            session,
            base + "/images/generations",
            {
                "prompt": brief,
                "model": painting_model(mode, options),
                "size": size,
                "n": 1,
            },
            headers=auth_header(key),
        )
        image = result["data"][0]
        if image.get("b64_json"):
            return base64.b64decode(image["b64_json"])
        return await download(session, image["url"])

    async def bailian_image(self, session, base, options, brief, size, *, reference=None):
        key = options.get("bailian_api_key", "").strip() or os.getenv(
            "DASHSCOPE_API_KEY", ""
        ).strip()
        if not key:
            raise StudioError("请在绘画设置填写百炼 API Key，或设置 DASHSCOPE_API_KEY。")
        address = urlparse(base)
        token_plan_base = (
            address.scheme == "https"
            and address.netloc in TOKEN_PLAN_HOSTS
            and address.path == "/compatible-mode/v1"
        )
        native_base = address.path in ("", "/api/v1", BAILIAN_IMAGE_PATH)
        if (
            not (native_base or token_plan_base)
            or address.params
            or address.query
            or address.fragment
        ):
            raise StudioError("请填写百炼接入域名、Token Plan 接入地址或原生文生图接口地址。")
        endpoint = address._replace(path=BAILIAN_IMAGE_PATH).geturl()
        model = painting_model(BAILIAN, options)
        content = [{"text": brief}]
        if reference and model in BAILIAN_REFERENCE_MODELS:
            content = [
                {"image": await asyncio.to_thread(encode_reference, reference)},
                {"text": "参考图用于保持同一主体的外观或指定画风。场景和动作按本次要求。\n" + brief},
            ]
        result = await request_json(
            session,
            endpoint,
            {
                "model": model,
                "input": {"messages": [{"role": "user", "content": content}]},
                "parameters": {"size": size.replace("x", "*"), "n": 1},
            },
            headers=auth_header(key),
            service=BAILIAN,
        )
        if result.get("code"):
            raise StudioError("百炼绘画请求失败。请检查接入地址、模型权限和百炼控制台。")
        for choice in (result.get("output") or {}).get("choices") or []:
            for item in (choice.get("message") or {}).get("content") or []:
                url = item.get("image")
                if isinstance(url, str) and url.startswith(("https://", "http://")):
                    return await download(session, url)
        raise StudioError("阿里云百炼没有返回可下载的图片。")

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
