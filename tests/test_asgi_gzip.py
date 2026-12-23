import gzip
import threading
import zlib

import anyio
import pytest
from starlette.applications import Starlette
from starlette.middleware import Middleware
from asgi_gzip import GZipMiddleware, GZipResponder
from starlette.responses import PlainTextResponse, StreamingResponse
from starlette.responses import Response
from starlette.routing import Route


def test_gzip_responses(test_client_factory):
    def homepage(request):
        return PlainTextResponse("x" * 4000, status_code=200)

    app = Starlette(
        routes=[Route("/", endpoint=homepage)],
        middleware=[Middleware(GZipMiddleware)],
    )

    client = test_client_factory(app)
    response = client.get("/", headers={"accept-encoding": "gzip"})
    assert response.status_code == 200
    assert response.text == "x" * 4000
    assert response.headers["Content-Encoding"] == "gzip"
    assert int(response.headers["Content-Length"]) < 4000


def test_gzip_not_in_accept_encoding(test_client_factory):
    def homepage(request):
        return PlainTextResponse("x" * 4000, status_code=200)

    app = Starlette(
        routes=[Route("/", endpoint=homepage)],
        middleware=[Middleware(GZipMiddleware)],
    )

    client = test_client_factory(app)
    response = client.get("/", headers={"accept-encoding": "identity"})
    assert response.status_code == 200
    assert response.text == "x" * 4000
    assert "Content-Encoding" not in response.headers
    assert int(response.headers["Content-Length"]) == 4000


def test_gzip_ignored_for_small_responses(test_client_factory):
    def homepage(request):
        return PlainTextResponse("OK", status_code=200)

    app = Starlette(
        routes=[Route("/", endpoint=homepage)],
        middleware=[Middleware(GZipMiddleware)],
    )

    client = test_client_factory(app)
    response = client.get("/", headers={"accept-encoding": "gzip"})
    assert response.status_code == 200
    assert response.text == "OK"
    assert "Content-Encoding" not in response.headers
    assert int(response.headers["Content-Length"]) == 2


def test_gzip_streaming_response(test_client_factory):
    def homepage(request):
        async def generator(bytes, count):
            for index in range(count):
                yield bytes

        streaming = generator(bytes=b"x" * 400, count=10)
        return StreamingResponse(streaming, status_code=200)

    app = Starlette(
        routes=[Route("/", endpoint=homepage)],
        middleware=[Middleware(GZipMiddleware)],
    )

    client = test_client_factory(app)
    response = client.get("/", headers={"accept-encoding": "gzip"})
    assert response.status_code == 200
    assert response.text == "x" * 4000
    assert response.headers["Content-Encoding"] == "gzip"
    assert "Content-Length" not in response.headers


def test_gzip_ignored_for_responses_with_encoding_set(test_client_factory):
    def homepage(request):
        async def generator(bytes, count):
            for index in range(count):
                yield bytes

        streaming = generator(bytes=b"x" * 400, count=10)
        return StreamingResponse(
            streaming, status_code=200, headers={"Content-Encoding": "br"}
        )

    app = Starlette(
        routes=[Route("/", endpoint=homepage)],
        middleware=[Middleware(GZipMiddleware)],
    )

    client = test_client_factory(app)
    response = client.get("/", headers={"accept-encoding": "gzip, br"})
    assert response.status_code == 200
    assert response.text == "x" * 4000
    assert response.headers["Content-Encoding"] == "br"
    assert "Content-Length" not in response.headers


def test_gzip_excluded_for_event_stream(test_client_factory):
    def homepage(request):
        return Response(
            content="data: hello\n\n" * 500,
            status_code=200,
            media_type="text/event-stream",
        )

    app = Starlette(
        routes=[Route("/", endpoint=homepage)],
        middleware=[Middleware(GZipMiddleware)],
    )

    client = test_client_factory(app)
    response = client.get("/", headers={"accept-encoding": "gzip"})
    assert response.status_code == 200
    assert response.text == "data: hello\n\n" * 500
    assert "Content-Encoding" not in response.headers


def run_asgi(messages, backend="asyncio", **kwargs):
    "Send these messages through GZipMiddleware, return what the client receives"
    received = []

    async def app(scope, receive, send):
        for message in messages:
            await send(message)

    async def send(message):
        received.append(message)

    async def main():
        scope = {"type": "http", "headers": [(b"accept-encoding", b"gzip")]}
        await GZipMiddleware(app, **kwargs)(scope, None, send)

    anyio.run(main, backend=backend)
    return received


def start(status=200, headers=(), **extra):
    return {
        "type": "http.response.start",
        "status": status,
        "headers": list(headers),
        **extra,
    }


def body(content, more_body=False):
    return {"type": "http.response.body", "body": content, "more_body": more_body}


@pytest.mark.parametrize("size,threaded", ((128 * 1024 - 1, False), (128 * 1024, True)))
def test_large_bodies_compressed_in_thread(
    anyio_backend_name, monkeypatch, size, threaded
):
    threads = []
    original = GZipResponder._compress_body

    def record_thread(self, *args):
        threads.append(threading.current_thread())
        return original(self, *args)

    monkeypatch.setattr(GZipResponder, "_compress_body", record_thread)
    content = b"x" * size
    messages = run_asgi([start(), body(content)], backend=anyio_backend_name)
    assert gzip.decompress(messages[1]["body"]) == content
    assert len(threads) == 1
    assert (threads[0] is not threading.current_thread()) == threaded


def test_streaming_chunks_are_flushed():
    messages = run_asgi([start(), body(b"one", True), body(b"two", True), body(b"")])
    decompressor = zlib.decompressobj(16 + zlib.MAX_WBITS)
    assert [decompressor.decompress(m["body"]) for m in messages[1:]] == [
        b"one",
        b"two",
        b"",
    ]


def test_partial_responses_not_compressed():
    messages = [start(status=206), body(b"x" * 4000)]
    assert run_asgi(messages) == [start(status=206), body(b"x" * 4000)]


@pytest.mark.parametrize(
    "content_type,kwargs,compressed",
    (
        (b"image/png", {}, False),
        (b"video/mp4", {}, False),
        (b"Text/Event-Stream; charset=utf-8", {}, False),
        (b"application/grpc+proto", {}, False),
        (b"image/svg+xml", {}, True),
        (b"image/png", {"exclude_content_types": ("text/csv",)}, True),
        (b"text/csv", {"exclude_content_types": ("text/csv",)}, False),
    ),
)
def test_exclude_content_types(content_type, kwargs, compressed):
    messages = run_asgi(
        [start(headers=[(b"content-type", content_type)]), body(b"x" * 4000)],
        **kwargs,
    )
    assert ((b"content-encoding", b"gzip") in messages[0]["headers"]) == compressed


def test_event_stream_headers_sent_immediately():
    message = start(headers=[(b"content-type", b"text/event-stream")])
    assert run_asgi([message]) == [message]


def test_trailers():
    trailers = {"type": "http.response.trailers", "headers": [(b"x-a", b"b")]}
    messages = run_asgi(
        [
            start(headers=[(b"content-length", b"4000")], trailers=True),
            body(b"x" * 4000),
            trailers,
        ]
    )
    assert "content-length" not in dict(
        (k.decode(), v) for k, v in messages[0]["headers"]
    )
    assert messages[-1] == trailers


def test_missing_headers():
    messages = run_asgi(
        [{"type": "http.response.start", "status": 200}, body(b"x" * 4000)]
    )
    assert (b"content-encoding", b"gzip") in messages[0]["headers"]


@pytest.mark.parametrize(
    "accept_encoding,compressed",
    (
        (["gzip"], True),
        (["GZip"], True),
        (["x-gzip"], True),
        (["gzip, deflate, br"], True),
        (["br;q=1.0, gzip;q=0.8, *;q=0.1"], True),
        (["gzip;q=0.001"], True),
        # The header can be sent more than once
        (["br", "gzip"], True),
        # q=0 means "not acceptable"
        (["gzip;q=0"], False),
        (["gzip;q=0.000"], False),
        (["gzip ; Q=0"], False),
        (["br, gzip; q=0"], False),
        (["gzip;q=0, *"], False),
        # Invalid q values are treated as not acceptable
        (["gzip;q=invalid"], False),
        (["gzip;q="], False),
        # Only an exact match on the coding name counts
        (["notgzip"], False),
        (["identity"], False),
        ([""], False),
        ([], False),
    ),
)
def test_accept_encoding(accept_encoding, compressed):
    async def app(scope, receive, send):
        await send(start())
        await send(body(b"x" * 4000))

    sent = []

    async def send(message):
        sent.append(message)

    scope = {
        "type": "http",
        "headers": [
            (b"accept-encoding", value.encode("latin-1")) for value in accept_encoding
        ],
    }
    anyio.run(GZipMiddleware(app), scope, None, send)
    headers = dict(sent[0]["headers"])
    assert headers[b"vary"] == b"Accept-Encoding"
    if compressed:
        assert headers[b"content-encoding"] == b"gzip"
        assert gzip.decompress(sent[1]["body"]) == b"x" * 4000
    else:
        assert b"content-encoding" not in headers
        assert sent[1]["body"] == b"x" * 4000
