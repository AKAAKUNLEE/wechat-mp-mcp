"""会员体系装配：把配置、库、引擎、路由拼成一个可用的服务对象。"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .config import MemberConfig
from .db import init_db
from .downloads import LibraryStore, ensure_library_file, make_engine, validate_library_file
from .router import Router


@dataclass
class MemberService:
    cfg: MemberConfig
    router: Router
    store: LibraryStore
    public_base_url: str

    def handle_text(self, openid: str, text: str, *, msg_id: str | None = None) -> Any:
        return self.router.handle_text(openid, text, msg_id=msg_id)

    def handle_event(self, openid: str, event: str, *, msg_id: str | None = None, raw: str = "") -> Any:
        return self.router.handle_event(openid, event, msg_id=msg_id, raw=raw)


def build(
    *,
    data_dir: Path | None = None,
    public_base_url: str = "",
    config: MemberConfig | None = None,
    create_library: bool = True,
) -> MemberService:
    cfg = config or MemberConfig.load(data_dir)
    cfg.member_dir.mkdir(parents=True, exist_ok=True)
    init_db(cfg.db_file)
    library_path = Path(cfg.library_file) if cfg.library_file else cfg.library_path
    ensure_library_file(library_path, create=create_library)
    store = LibraryStore(library_path)
    base = (public_base_url or "").rstrip("/")
    engine = make_engine(cfg, base or "https://example.invalid")
    router = Router(cfg, store, engine, base or "https://example.invalid")
    return MemberService(cfg=cfg, router=router, store=store, public_base_url=base)


def validate(data_dir: Path | None = None) -> dict[str, Any]:
    cfg = MemberConfig.load(data_dir)
    library_path = Path(cfg.library_file) if cfg.library_file else cfg.library_path
    return validate_library_file(library_path)
