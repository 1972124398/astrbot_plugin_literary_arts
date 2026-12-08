import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestServer
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from astrbot_plugin_literary_arts import media
from astrbot_plugin_literary_arts.works import Work


class Painting(unittest.IsolatedAsyncioTestCase):
    async def test_token_plan_compatible_base_reaches_native_image_endpoint(self):
        options = {
            "bailian_api_key": "test-token-plan",
            "bailian_model": "qwen-image-3.0-pro",
        }
        message = {"content": [{"image": "https://example.test/art"}]}
        response = {"output": {"choices": [{"message": message}]}}
        studio = media.Media({}, Path("."))
        for host in sorted(media.TOKEN_PLAN_HOSTS):
            with (
                self.subTest(host=host),
                patch.object(media, "request_json", return_value=response) as request,
                patch.object(media, "download", return_value=b"image") as download,
            ):
                session = object()
                base = f"https://{host}/compatible-mode/v1"
                result = await studio.bailian_image(
                    session, base, options, "插画", "1024x1024"
                )
                _, endpoint, payload = request.await_args.args
                self.assertEqual(endpoint, f"https://{host}{media.BAILIAN_IMAGE_PATH}")
                self.assertEqual(payload["model"], "qwen-image-3.0-pro")
                self.assertEqual(
                    request.await_args.kwargs["headers"],
                    {"Authorization": "Bearer test-token-plan"},
                )
                download.assert_awaited_once_with(session, "https://example.test/art")
                self.assertEqual(result, b"image")

    async def test_bailian_saves_png_with_selected_model_and_shape(self):
        pixels = io.BytesIO()
        Image.new("RGB", (3, 2), "orange").save(pixels, format="PNG")
        requests = []

        async def generate(request):
            requests.append((request.headers.get("Authorization"), await request.json()))
            image = str(request.url.with_path("/art.png").with_query(signature="test"))
            message = {"content": [{"text": "画已完成"}, {"image": image}]}
            return web.json_response({"output": {"choices": [{"message": message}]}})

        async def image_file(request):
            requests.append(
                (request.headers.get("Authorization"), request.query["signature"])
            )
            return web.Response(body=pixels.getvalue(), content_type="image/png")

        app = web.Application()
        app.router.add_post(media.BAILIAN_IMAGE_PATH, generate)
        app.router.add_get("/art.png", image_file)
        async with TestServer(app) as server:
            with tempfile.TemporaryDirectory() as directory:
                options = {
                    "backend": media.BAILIAN,
                    "shape": "横幅",
                    "bailian_model": "qwen-image-3.0",
                    "bailian_api_key": "bailian-test-key",
                    "bailian_base_url": str(server.make_url("/api/v1/")),
                    "base_url": "https://old.example/v1",
                    "api_key": "old-key",
                    "model": "old-model",
                    "fallback": False,
                }
                work = Work("one", "paint", "夜航", "", brief="海上的灯")
                studio = media.Media({"painting": options}, Path(directory))
                with patch.dict("os.environ", {"DASHSCOPE_API_KEY": "env-key"}):
                    self.assertFalse(await studio.render(work))
                self.assertEqual(work.medium, media.BAILIAN)
                self.assertEqual(work.asset, "one.png")
                with Image.open(Path(directory) / work.asset) as picture:
                    self.assertEqual(picture.format, "PNG")
                    self.assertEqual(picture.size, (3, 2))

        self.assertEqual(
            requests,
            [
                (
                    "Bearer bailian-test-key",
                    {
                        "model": "qwen-image-3.0",
                        "input": {
                            "messages": [{"role": "user", "content": [{"text": "海上的灯"}]}]
                        },
                        "parameters": {"size": "1536*1024", "n": 1},
                    },
                ),
                (None, "test"),
            ],
        )

    async def test_bailian_defaults_with_environment_key_and_reports_http_failure(self):
        requests = []

        async def reject(request):
            requests.append((request.headers.get("Authorization"), await request.json()))
            return web.json_response({"code": "InvalidApiKey"}, status=401)

        app = web.Application()
        app.router.add_post(media.BAILIAN_IMAGE_PATH, reject)
        options = {"backend": media.BAILIAN, "fallback": False}
        work = Work("two", "paint", "落日", "", brief="海上的落日")
        async with TestServer(app) as server:
            with (
                tempfile.TemporaryDirectory() as directory,
                patch.object(media, "BAILIAN_BASE_URL", str(server.make_url("")).rstrip("/")),
                patch.dict("os.environ", {"DASHSCOPE_API_KEY": "env-key"}),
            ):
                studio = media.Media({"painting": options}, Path(directory))
                with self.assertRaisesRegex(media.StudioError, "阿里云百炼返回 HTTP 401"):
                    await studio.render(work)
                self.assertEqual(list(Path(directory).iterdir()), [])

        [(auth, payload)] = requests
        self.assertEqual(auth, "Bearer env-key")
        self.assertEqual(payload["model"], "wan2.7-image")
        self.assertEqual(payload["parameters"], {"size": "1024*1024", "n": 1})

    async def test_bailian_missing_key_uses_existing_fallback_setting(self):
        options = {
            "backend": media.BAILIAN,
            "api_key": "old-key",
            "fallback": False,
        }
        work = Work("two", "paint", "落日", "", brief="海上的落日")
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.dict("os.environ", {"DASHSCOPE_API_KEY": ""}),
        ):
            studio = media.Media({"painting": options}, Path(directory))
            with self.assertRaisesRegex(media.StudioError, "百炼 API Key"):
                await studio.render(work)
            self.assertEqual(list(Path(directory).iterdir()), [])

            options["fallback"] = True
            self.assertTrue(await studio.render(work))
            self.assertEqual(work.medium, "本地插画")
            self.assertTrue((Path(directory) / work.asset).is_file())
