"""Maintain existing AI manuals from the authenticated backend console only."""
import argparse
import hashlib
import json
import sys
from uuid import uuid4

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.modules.access.models import Team  # noqa: F401 - register the audit FK outside the web app
from app.modules.token_management.manual_catalog import ManualEdit
from app.modules.token_management.manual_service import SERVER_EDITOR_ID, ManualService


class Article(ManualEdit):
    id: str


def run(session, action, slug, source):
    service = ManualService(session)
    if action == "read":
        article = service.inspect(slug)
        return {field: article[field] for field in ("id", "version", "body")}

    change = Article.model_validate_json(source.read())
    if change.id != slug:
        raise HTTPException(409, "手册编号与正文来源不一致")
    digest = hashlib.sha256(change.body.encode()).hexdigest()
    if action == "check":
        current = service.check_edit(slug, change)
        return {"id": slug, "version": current.version, "changed": current.body != change.body,
                "sha256": digest}

    if action != "update":
        raise ValueError("未知操作")
    saved = service.edit(slug, change, SERVER_EDITOR_ID, "manual-cli-" + uuid4().hex)
    # Re-read in a fresh transaction, including when the previous attempt lost its reply.
    session.rollback()
    latest = service.inspect(slug)
    if latest["body"] != change.body or latest["version"] != saved["version"]:
        raise HTTPException(409, "回读时手册已有新版本，请重新读取")
    return {"id": slug, "version": latest["version"], "sha256": digest}


def main(argv=None):
    parser = argparse.ArgumentParser(description="后台读取、校验或更新一篇现有 AI 手册")
    parser.add_argument("action", choices=("read", "check", "update"))
    parser.add_argument("slug", help="手册编号")
    args = parser.parse_args(argv)
    try:
        engine = create_engine(str(get_settings().database_url), hide_parameters=True)
        with Session(engine) as session:
            result = run(session, args.action, args.slug, sys.stdin.buffer)
        sys.stdout.buffer.write((json.dumps(result, ensure_ascii=False) + "\n").encode())
        return 0
    except ValidationError:
        print("正文或版本无效，请核对输入，去掉凭据和云盘链接", file=sys.stderr)
    except HTTPException as exc:
        print(f"{exc.status_code} {exc.detail}", file=sys.stderr)
    except Exception as exc:
        # Validation input, driver errors and SQL parameters may contain private data.
        print(f"结果未确认，请先回读核对（{type(exc).__name__}）", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
