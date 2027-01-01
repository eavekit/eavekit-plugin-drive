"""上传先认人、再收内容，收的时候就管大小。直接喂 ASGI，数得出服务器收了几段。"""

import asyncio

import pytest

MB = 1024 * 1024
UP = "files:view files:upload files:edit"


def send(lab, path, can, size, *, told=True, field="file"):
    """发一个 size 字节的表单，返回（状态码，收走了多少字节，报错）。told 是请求头里写不写长度。"""
    head = f'--x\r\nContent-Disposition: form-data; name="{field}"; filename="a.txt"\r\nContent-Type: text/plain\r\n\r\n'.encode()
    tail = b"\r\n--x--\r\n"
    headers = [(b"host", b"t"), (b"content-type", b"multipart/form-data; boundary=x")]
    if told:
        headers.append((b"content-length", str(len(head) + size + len(tail)).encode()))
    else:
        headers.append((b"transfer-encoding", b"chunked"))
    if can is not None:
        headers.append((b"x-can", can.encode()))
    taken, said = 0, []

    def parts():
        yield head
        for at in range(0, size, 65536):
            yield b"a" * min(65536, size - at)
        yield tail

    body = parts()

    async def receive():
        nonlocal taken
        part = next(body, None)
        if part is None:
            return {"type": "http.disconnect"}
        taken += len(part)
        return {"type": "http.request", "body": part, "more_body": part is not tail}

    async def reply(message):
        said.append(message)

    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST", "path": path, "raw_path": path.encode(), "root_path": "",
             "scheme": "http", "query_string": b"", "headers": headers, "client": ("127.0.0.1", 1), "server": ("t", 80)}
    asyncio.run(lab.app(scope, receive, reply))
    return said[0]["status"], taken, b"".join(m.get("body", b"") for m in said[1:]).decode()


@pytest.fixture
def small(lab):
    lab.site.stored["max_upload_mb"] = 1
    lab.one = lab.client(UP).post("/files", files={"file": ("一.txt", b"x")}).json()["id"]
    return lab


@pytest.fixture(params=["/files", "/files/{one}/versions"])
def path(request, small):
    return request.param.format(one=small.one)


@pytest.mark.parametrize(("can", "status"), [(None, 401), ("", 403), ("files:view", 403)])
def test_nothing_is_taken_from_those_who_may_not(small, path, can, status):
    assert send(small, path, can, 3 * MB)[:2] == (status, 0)


def test_too_large_is_refused_before_it_is_taken(small, path):
    status, taken, said = send(small, path, UP, 20 * MB)
    assert (status, taken) == (413, 0) and "1 MB" in said


def test_without_a_length_it_stops_at_the_limit(small, path):
    status, taken, said = send(small, path, UP, 20 * MB, told=False)
    assert status == 413 and taken < 4 * MB and "1 MB" in said


@pytest.mark.parametrize("told", [True, False])
def test_the_largest_allowed_still_goes_in(small, path, told):
    assert send(small, path, UP, MB, told=told)[0] == 201
    assert send(small, path, UP, MB + 1, told=told)[0] == 413


def test_the_limit_follows_the_setting(small, path):
    small.site.stored["max_upload_mb"] = 5
    assert send(small, path, UP, 4 * MB)[0] == 201


def test_a_poster_is_not_taken_either(small):
    assert send(small, f"/files/{small.one}/poster", None, 3 * MB, field="image")[:2] == (401, 0)
    assert send(small, f"/files/{small.one}/poster", UP, 60 * MB, field="image")[:2] == (413, 0)
