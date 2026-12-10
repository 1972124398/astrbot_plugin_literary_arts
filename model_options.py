"""Read the model catalog of an API already configured for generation."""

import asyncio
import json
from urllib.parse import urlsplit

import aiohttp


def set_model_options(field, selected, models, empty_label):
    options = {"": empty_label, **dict.fromkeys(models)}
    if isinstance(selected, str) and selected and selected not in options:
        options[selected] = f"{selected}（当前配置）"
    field.update(options=list(options), labels=[label or model for model, label in options.items()])


async def list_models(url, key, *, ace_step=False):
    try:
        parsed = urlsplit(url)
        if (parsed.scheme not in {"http", "https"} or not parsed.hostname
                or parsed.username or parsed.password or parsed.query or parsed.fragment):
            return []
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        async with (
            aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=3)) as session,
            session.get(url, headers=headers, allow_redirects=False) as response,
        ):
            if response.status != 200:
                return []
            body = bytearray()
            async for chunk in response.content.iter_chunked(16384):
                body.extend(chunk)
                if len(body) > 512 * 1024:
                    return []
        payload = json.loads(body)
        data = payload.get("data") if isinstance(payload, dict) else None
        if ace_step:
            data = data.get("models") if isinstance(data, dict) else None
        if not isinstance(data, list):
            return []
        field = "name" if ace_step else "id"
        return sorted({
            row[field].strip()
            for row in data
            if isinstance(row, dict) and isinstance(row.get(field), str) and row[field].strip()
        })
    except (aiohttp.ClientError, TimeoutError, ValueError):
        return []


async def configure_model_choices(config):
    schema = getattr(config, "schema", None)
    if not schema:
        return

    painting = config.get("painting") or {}
    music = config.get("music") or {}
    jobs = {}
    image_base = str(painting.get("base_url") or "").strip().rstrip("/")
    if painting.get("backend") == "OpenAI 兼容" and image_base:
        jobs["image"] = list_models(image_base + "/models", str(painting.get("api_key") or "").strip())
    music_base = str(music.get("base_url") or "").strip().rstrip("/")
    if music.get("backend") == "ACE-Step 1.5" and music_base:
        jobs["music"] = list_models(music_base + "/v1/models", str(music.get("api_key") or "").strip(), ace_step=True)

    catalogs = dict(zip(jobs, await asyncio.gather(*jobs.values())))
    image_models = catalogs.get("image") or ("gpt-image-2.5-sunburst", "gpt-image-2.5-flare", "gpt-image-1")
    music_models = catalogs.get("music") or ("acestep-v15-turbo", "acestep-v15-base", "acestep-v15-sft")
    painting_schema = schema["painting"]["items"]
    set_model_options(painting_schema["model"], painting.get("model"), image_models, "使用默认模型")
    set_model_options(
        painting_schema["bailian_model"],
        painting.get("bailian_model"),
        ("wan2.7-image", "wan2.7-image-pro", "qwen-image-3.0", "qwen-image-3.0-pro", "qwen-image-2.0", "qwen-image-2.0-pro"),
        "默认 · wan2.7-image",
    )
    set_model_options(schema["music"]["items"]["model"], music.get("model"), music_models, "使用服务端默认模型")
