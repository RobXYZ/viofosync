"""Response classes shared by the routers."""
from __future__ import annotations

import logging
import os
from urllib.parse import quote

import anyio
from fastapi import Request
from starlette.responses import FileResponse, RedirectResponse, Response
from starlette.types import Receive, Scope, Send

log = logging.getLogger("viofosync.responses")

# Both must match nginx/viofosync.conf: the header it sets on requests it
# passes to the app, and where it serves the recordings folder.
MEDIA_HEADER = "X-Viofosync-Media"
MEDIA_PREFIX = "/media/"


class VideoFileResponse(FileResponse):
    """A ``FileResponse`` that stops reading the file when the client hangs up.

    ``FileResponse`` reads the whole requested range even after a disconnect.
    Safari drops and reopens open-ended video range requests several times a
    second, so without this the abandoned reads swamp the disk. Like
    ``StreamingResponse``, this cancels the transfer on ``http.disconnect``.
    """

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        async with anyio.create_task_group() as tg:

            async def transfer() -> None:
                await FileResponse.__call__(self, scope, receive, send)
                tg.cancel_scope.cancel()

            tg.start_soon(transfer)
            while (await receive())["type"] != "http.disconnect":
                pass
            tg.cancel_scope.cancel()


def media_link(rel_path: str, filename: str | None = None) -> str:
    """The /media/ URL nginx serves ``rel_path`` (relative to the
    recordings folder) at.

    With ``filename``, nginx sends it as a download under that name. The
    name is percent-encoded in ``name=``, the form ``filename*=UTF-8''…``
    takes, so nginx copies it into the header as it is.
    """
    url = MEDIA_PREFIX + quote(rel_path)
    if filename:
        url += "?name=" + quote(filename, safe="")
    return url


# Where nginx/viofosync.conf serves /media/ from, in nginx's container.
NGINX_ROOT = "/recordings"

_warned_outside = False
_noted_root = False


def video_response(
    request: Request,
    path: str,
    recordings: str,
    filename: str | None = None,
) -> Response:
    """Serve a video, or redirect the browser to nginx for it.

    Requests that came through nginx/viofosync.conf carry
    ``X-Viofosync-Media`` (nginx overwrites any the browser sent); they get
    a redirect to the file's /media/ URL, which the browser then uses for
    every range request. Otherwise, or for a file outside the recordings
    folder, the app serves it. The caller has already checked the session
    and that the file exists.
    """
    if request.headers.get(MEDIA_HEADER):
        root = os.path.abspath(recordings)
        target = os.path.abspath(path)
        if os.path.commonpath([root, target]) == root and target != root:
            rel = os.path.relpath(target, root).replace(os.sep, "/")
            global _noted_root
            if not _noted_root:
                _noted_root = True
                if root != NGINX_ROOT:
                    log.info(
                        "Sending video to nginx under /media/, relative to "
                        "the recordings folder %s. nginx/viofosync.conf "
                        "serves /media/ from %s in its own container, so "
                        "mount that same folder there. (Logged once.)",
                        root, NGINX_ROOT,
                    )
            return RedirectResponse(
                media_link(rel, filename),
                status_code=302,
                headers={"Cache-Control": "no-store"},
            )
        global _warned_outside
        if not _warned_outside:
            _warned_outside = True
            log.warning(
                "%s is outside the recordings folder %s, so nginx can't "
                "serve it and the app is sending it instead. Videos like "
                "it will play more slowly. (Logged once.)",
                path, recordings,
            )
    return VideoFileResponse(path, media_type="video/mp4", filename=filename)
