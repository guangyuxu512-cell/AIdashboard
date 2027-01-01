"""Import private Markdown over stdin. No Drive session, HTTP endpoint or credential in the bundle."""
import sys
from typing import Literal

from pydantic import BaseModel, ConfigDict
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.modules.users.models import User  # noqa: F401 - register the editor foreign key in the standalone CLI

from .manual_catalog import ManualSeed
from .manual_service import ManualService


class Bundle(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schemaVersion: Literal[1]
    items: list[ManualSeed]


def main():
    try:
        batch = Bundle.model_validate_json(sys.stdin.buffer.read())
        engine = create_engine(str(get_settings().database_url), hide_parameters=True)
        with Session(engine) as session:
            added = ManualService(session).import_once(batch.items)
        print(f"新增 {added}，已核对 {len(batch.items)}")
    except Exception as exc:
        # Validation and database exceptions may contain private data or a DSN.
        print(f"导入未确认，请核对数据和版本（{type(exc).__name__}）", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
