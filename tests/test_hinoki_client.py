import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

from hinoki_client import HinokiClient, HinokiError


class FakeHandler(BaseHTTPRequestHandler):
    requests = []
    responses = []

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length))
        type(self).requests.append((self.path, self.headers, body))
        status, response_body, content_type = type(self).responses.pop(0)
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.end_headers()
        self.wfile.write(response_body)

    def log_message(self, format, *args):
        pass


class HinokiClientTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeHandler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base_url = "http://127.0.0.1:{}/v1".format(cls.server.server_port)

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()

    def setUp(self):
        FakeHandler.requests = []
        FakeHandler.responses = []

    def respond(self, status, body, content_type="application/json"):
        encoded = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
        FakeHandler.responses.append((status, encoded, content_type))

    def client(self, **kwargs):
        return HinokiClient(base_url=self.base_url, **kwargs)

    def test_request_body_and_auth_header(self):
        self.respond(
            200,
            {
                "model": "hinoki/hinoki-offensive-one",
                "choices": [
                    {
                        "message": {"content": "answer", "reasoning_content": "thought"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"total_tokens": 4},
            },
        )
        result = self.client(api_key="proxy-key", model="test-model").chat(
            [{"role": "user", "content": "hello"}],
            max_tokens=22,
            temperature=0.25,
        )
        path, headers, body = FakeHandler.requests[0]
        self.assertEqual(path, "/v1/chat/completions")
        self.assertEqual(headers["Authorization"], "Bearer proxy-key")
        self.assertEqual(
            body,
            {
                "model": "test-model",
                "messages": [{"role": "user", "content": "hello"}],
                "max_tokens": 22,
                "temperature": 0.25,
            },
        )
        self.assertEqual(result["text"], "answer")
        self.assertEqual(result["reasoning"], "thought")
        self.assertEqual(result["model"], "hinoki/hinoki-offensive-one")
        self.assertEqual(result["usage"], {"total_tokens": 4})
        self.assertEqual(result["finish_reason"], "stop")

    def test_no_auth_header_when_key_is_unset(self):
        self.respond(
            200,
            {"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]},
        )
        self.client(api_key="").chat([{"role": "user", "content": "hi"}])
        self.assertNotIn("Authorization", FakeHandler.requests[0][1])

    def test_empty_model_string_is_sent_without_validation(self):
        self.respond(
            200,
            {"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]},
        )
        self.client().chat([{"role": "user", "content": "hi"}], model="")
        self.assertEqual(FakeHandler.requests[0][2]["model"], "")

    def test_empty_messages_rejected_locally(self):
        with self.assertRaises(HinokiError) as caught:
            self.client().chat([])
        self.assertIsNone(caught.exception.status)
        self.assertEqual(caught.exception.error_type, "invalid_request_error")
        self.assertEqual(FakeHandler.requests, [])

    def test_http_400_error_is_exposed(self):
        error_body = {"error": {"type": "invalid_request_error", "message": "bad input"}}
        self.respond(400, error_body)
        with self.assertRaises(HinokiError) as caught:
            self.client().chat([{"role": "user", "content": "hi"}])
        self.assertEqual(caught.exception.status, 400)
        self.assertEqual(caught.exception.type, "invalid_request_error")
        self.assertEqual(caught.exception.body, error_body)
        self.assertEqual(len(FakeHandler.requests), 1)

    def test_retries_429_twice_then_succeeds(self):
        self.respond(429, {"error": {"type": "rate_limit_error"}})
        self.respond(429, {"error": {"type": "rate_limit_error"}})
        self.respond(
            200,
            {"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]},
        )
        with patch("hinoki_client.time.sleep"):
            result = self.client().chat([{"role": "user", "content": "hi"}])
        self.assertEqual(result["text"], "ok")
        self.assertEqual(len(FakeHandler.requests), 3)

    def test_retries_server_error_twice_then_surfaces_final_error(self):
        body = {"error": {"type": "server_error", "message": "try again"}}
        self.respond(503, body)
        self.respond(503, body)
        self.respond(503, body)
        with patch("hinoki_client.time.sleep"):
            with self.assertRaises(HinokiError) as caught:
                self.client().chat([{"role": "user", "content": "hi"}])
        self.assertEqual(caught.exception.status, 503)
        self.assertEqual(caught.exception.body, body)
        self.assertEqual(len(FakeHandler.requests), 3)

    def test_stream_assembles_content_and_reasoning_separately(self):
        events = [
            {"choices": [{"delta": {"reasoning_content": "think "}}]},
            {"choices": [{"delta": {"content": "hello"}}]},
            {
                "model": "hinoki/hinoki-offensive-one",
                "choices": [{"delta": {"content": "!"}, "finish_reason": "stop"}],
                "usage": {"total_tokens": 7},
            },
        ]
        data = b"".join(
            b"data: " + json.dumps(event).encode("utf-8") + b"\n\n" for event in events
        ) + b"data: [DONE]\n\n"
        self.respond(200, data, "text/event-stream")
        stream = self.client().chat([{"role": "user", "content": "hi"}], stream=True)
        chunks = list(stream)
        self.assertEqual("".join(chunk["text"] for chunk in chunks), "hello!")
        self.assertEqual("".join(chunk["reasoning"] for chunk in chunks), "think ")
        self.assertEqual(stream.text, "hello!")
        self.assertEqual(stream.reasoning, "think ")
        self.assertEqual(stream.model, "hinoki/hinoki-offensive-one")
        self.assertEqual(stream.usage, {"total_tokens": 7})
        self.assertEqual(stream.finish_reason, "stop")
        self.assertTrue(stream.done)


if __name__ == "__main__":
    unittest.main()
