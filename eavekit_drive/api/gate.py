"""上传的接口先认人、再收内容，收的时候就管大小。

FastAPI 先把整个表单收下来、写进临时文件，才轮到查登录和权限，接口里再管大小已经晚了。
所以在它前面加一道：没有权限的、写明了太大的，一个字节也不收；没写多大的，收到超了就停。"""

from collections.abc import Callable
from typing import Any

import anyio
from eavekit import i18n
from fastapi import HTTPException, Request, Response
from fastapi.routing import APIRoute

from .. import space
from ..text import T

MB = 1024 * 1024
SPARE = 2 * MB  # 表单里文件以外的部分：说明、标签和分隔行


def gate(who: Any, most: Callable[[], int]) -> type[APIRoute]:
    """接口用的 route_class。who 是要哪种权限的人，most 给出文件最大多少字节，每次请求现问，设置改了马上管用。"""

    async def enter(user: who) -> Response:  # type: ignore[valid-type]
        return Response(status_code=204)

    class Gate(APIRoute):
        def get_route_handler(self) -> Callable[[Request], Any]:
            handle = super().get_route_handler()

            async def guarded(request: Request) -> Response:
                # 单独走一遍认人：查完就把数据库连接还回去，不占着它等内容传完
                if refused := await ask(enter, request):
                    return refused
                limit = most()
                told = request.headers.get("content-length", "")
                if told.isdecimal() and int(told) > limit + SPARE:
                    raise too_large(limit)
                space.check_disk(int(told) if told.isdecimal() else 0, spooled=True)
                return await handle(Request(request.scope, counted(request.receive, limit)))

            return guarded

    return Gate


def too_large(limit: int) -> HTTPException:
    return HTTPException(413, i18n.local(T("large", mb=limit // MB)))


def counted(receive: Any, limit: int) -> Any:
    taken = 0

    async def inner() -> Any:
        nonlocal taken
        message = await receive()
        taken += len(message.get("body", b""))
        if taken > limit + SPARE:
            raise too_large(limit)
        return message

    return inner


async def ask(enter: Any, request: Request) -> Response | None:
    """能进就返回空，不能进就返回站点给的那个回答。出错的样子由站点定，所以整个走一遍，不自己拼。"""
    site = request.scope.get("app")
    door = APIRoute("/", enter, methods=[request.method], dependency_overrides_provider=site)
    said: list[Any] = []
    empty = [{"type": "http.request", "body": b"", "more_body": False}]

    async def receive() -> Any:
        if empty:
            return empty.pop()
        await anyio.sleep_forever()

    async def send(message: Any) -> None:
        said.append(message)

    await door.app(dict(request.scope), receive, send)
    start = next(m for m in said if m["type"] == "http.response.start")
    if start["status"] == 204:
        return None
    out = Response(b"".join(m.get("body", b"") for m in said if m["type"] == "http.response.body"), start["status"])
    out.raw_headers = list(start["headers"])
    return out
