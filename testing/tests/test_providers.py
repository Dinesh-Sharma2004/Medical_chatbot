import json
import os
import unittest
from unittest.mock import patch

import httpx
from backend import providers


class ProviderTests(unittest.TestCase):
    def test_three_providers_generate_and_stream(self):
        rows = [{"provider": p, "model_id": "study-model"} for p in providers.PROVIDERS]
        env = {
            "GROQ_API_KEYS": "a",
            "NVIDIA_NIM_API_KEY": "b",
            "OPENROUTER_API_KEY": "c",
            "AI_MODEL_CATALOG_JSON": json.dumps(rows),
        }
        with patch.dict(os.environ, env):
            for provider in providers.PROVIDERS:

                def reply(request):
                    body = json.loads(request.content)
                    self.assertEqual(body["model"], "study-model")
                    self.assertEqual(body["messages"][0]["content"], "grounded prompt")
                    if body["stream"]:
                        return httpx.Response(
                            200,
                            text='data: {"choices":[{"delta":{"content":"ok"}}]}\n\ndata: [DONE]\n\n',
                        )
                    return httpx.Response(
                        200, json={"choices": [{"message": {"content": "ok"}}]}
                    )

                with (
                    httpx.Client(transport=httpx.MockTransport(reply)) as client,
                    patch.object(providers, "client", return_value=client),
                ):
                    selection = providers.select(provider, "study-model")
                    for stream in [False, True]:
                        self.assertEqual(
                            list(
                                providers.completion(
                                    selection, "grounded prompt", stream
                                )
                            ),
                            ["ok"],
                        )

    def test_empty_truncated_and_provider_errors(self):
        responses = [
            httpx.Response(401),
            httpx.Response(403),
            httpx.Response(404),
            httpx.Response(413),
            httpx.Response(200, text="data: [DONE]\n"),
            httpx.Response(
                200, text='data: {"choices":[{"delta":{"content":"partial"}}]}\n'
            ),
        ]
        with patch.dict(os.environ, GROQ_API_KEYS="test"):
            for response in responses:
                with (
                    httpx.Client(
                        transport=httpx.MockTransport(lambda req: response)
                    ) as client,
                    patch.object(providers, "client", return_value=client),
                ):
                    with self.assertRaises(ValueError):
                        list(
                            providers.completion(
                                ("groq", "model"), "grounded prompt", True
                            )
                        )

    def test_transient_retry_keeps_model(self):
        called = []

        def reply(req):
            called.append(json.loads(req.content)["model"])
            if len(called) == 1:
                return httpx.Response(429)
            return httpx.Response(
                200, json={"choices": [{"message": {"content": "ok"}}]}
            )

        with (
            httpx.Client(transport=httpx.MockTransport(reply)) as client,
            patch.object(providers, "client", return_value=client),
            patch.object(providers.time, "sleep"),
            patch.dict(os.environ, GROQ_API_KEYS="one,two"),
        ):
            self.assertEqual(
                list(providers.completion(("groq", "chosen"), "grounded prompt")),
                ["ok"],
            )
        self.assertEqual(called, ["chosen", "chosen"])
