"""Optional, private YouTube session for the bot's sign-in retry."""
import base64
import logging
import os
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

logger = logging.getLogger(__name__)


def _youtube_only(raw: str) -> str:
    lines = raw.splitlines()
    if not lines or lines[0].strip() not in ("# Netscape HTTP Cookie File", "# HTTP Cookie File"):
        raise ValueError
    filtered = ["# Netscape HTTP Cookie File"]
    has_login = False
    for row in lines[1:]:
        row = row.removeprefix("#HttpOnly_")
        if not row or row.startswith("#"):
            continue
        fields = row.split("\t")
        domain = fields[0].lower()
        host = domain.removeprefix(".")
        if host != "youtube.com" and not host.endswith(".youtube.com"):
            continue
        if len(fields) != 7:
            raise ValueError
        _, _, path, secure, expires, name, value = fields
        if not path.startswith("/") or secure not in ("TRUE", "FALSE") or not name:
            raise ValueError
        if expires and not (expires.isascii() and expires.isdecimal()):
            raise ValueError
        if expires and 0 < int(expires) <= time.time():
            continue
        if name in {"SAPISID", "__Secure-3PAPISID", "__Secure-1PAPISID"} and value:
            has_login = True
        fields[:2] = [domain, "TRUE" if domain.startswith(".") else "FALSE"]
        filtered.append("\t".join(fields))
    if not has_login:
        raise ValueError
    return "\n".join(filtered) + "\n"


@dataclass(frozen=True)
class YouTubeSession:
    cookies: str = field(default="", repr=False)
    allowed_ids: frozenset[int] = frozenset()

    @classmethod
    def from_env(cls, admin_id: int | None):
        encoded = os.getenv("YOUTUBE_COOKIES_B64", "").strip()
        filename = os.getenv("YOUTUBE_COOKIES_FILE", "").strip() or os.getenv("COOKIES_FILE", "").strip()
        if not (encoded or filename):
            return cls()
        try:
            allowed = {int(i) for i in os.getenv("YOUTUBE_ALLOWED_IDS", "").split(",") if i.strip()}
            if admin_id:
                allowed.add(admin_id)
            if not allowed or any(i <= 0 for i in allowed):
                raise ValueError
            if encoded:
                raw = base64.b64decode("".join(encoded.split()), validate=True).decode("utf-8-sig")
            else:
                raw = Path(filename).expanduser().read_text(encoding="utf-8-sig")
            return cls(_youtube_only(raw), frozenset(allowed))
        except (ValueError, OSError):
            logger.warning("YouTube session disabled: check allowed IDs and Netscape cookies")
            return cls()

    def permits(self, user_id: int | None, chat_id: int | None) -> bool:
        return bool(self.cookies) and user_id == chat_id and user_id in self.allowed_ids

    @contextmanager
    def private_copy(self):
        # yt-dlp updates its jar on close. Never overwrite the source or share a
        # writable file across jobs. Keep cookies outside the media directory.
        with tempfile.TemporaryDirectory(prefix="yt-session-") as directory:
            path = Path(directory) / "cookies.txt"
            path.touch(mode=0o600)
            path.write_text(self.cookies, encoding="utf-8")
            yield path
