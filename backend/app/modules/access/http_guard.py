from urllib.parse import urlsplit

from fastapi import HTTPException, Request

from app.core.config import Settings


def require_same_origin(request: Request, settings: Settings) -> None:
    origin = request.headers.get("origin", "")
    try:
        parsed = urlsplit(origin)
    except ValueError:
        raise HTTPException(403, "请求来源无效") from None
    host = request.headers.get("host", "").lower()
    allowed_schemes = {"https"} if settings.runtime_environment == "production" else {"http", "https"}
    if (parsed.scheme not in allowed_schemes or not host or parsed.netloc.lower() != host
            or parsed.username or parsed.password or parsed.path or parsed.query or parsed.fragment
            or request.headers.get("sec-fetch-site") not in (None, "same-origin")):
        raise HTTPException(403, "请求来源无效")
