"""运行配置：全部来自环境变量，便于 Docker 部署。"""
from __future__ import annotations

import os
import secrets
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Config:
    host: str
    port: int
    data_dir: Path
    db_path: Path
    room_name: str
    secret: bytes
    session_days: int
    admin_user: str
    admin_password: str
    seed_users: str
    allow_registration: bool = True
    https_port: int = 0
    tls_cert: str = ""
    tls_key: str = ""
    tls_san: str = "DNS:localhost,IP:127.0.0.1"
    https_redirect: bool = True

    @classmethod
    def from_env(
        cls,
        *,
        host: str | None = None,
        port: int | None = None,
        data_dir: str | None = None,
    ) -> "Config":
        resolved_data = Path(data_dir or os.environ.get("CHAT_DATA_DIR", "./data")).resolve()
        resolved_data.mkdir(parents=True, exist_ok=True)
        secret = _load_secret(resolved_data)
        return cls(
            host=host or os.environ.get("CHAT_HOST", "127.0.0.1"),
            port=port if port is not None else int(os.environ.get("CHAT_PORT", "8787")),
            data_dir=resolved_data,
            db_path=resolved_data / "chat.db",
            room_name=os.environ.get("CHAT_ROOM_NAME", "大厅").strip() or "大厅",
            secret=secret,
            session_days=max(1, int(os.environ.get("CHAT_SESSION_DAYS", "30"))),
            admin_user=os.environ.get("CHAT_ADMIN_USER", "admin").strip() or "admin",
            admin_password=os.environ.get("CHAT_ADMIN_PASSWORD", ""),
            seed_users=os.environ.get("CHAT_SEED_USERS", ""),
            allow_registration=os.environ.get("CHAT_ALLOW_REGISTRATION", "1").strip().lower()
            not in ("0", "false", "no", "off"),
            https_port=int(os.environ.get("CHAT_HTTPS_PORT", "0") or "0"),
            tls_cert=os.environ.get("CHAT_TLS_CERT", "").strip() or str(resolved_data / "tls" / "cert.pem"),
            tls_key=os.environ.get("CHAT_TLS_KEY", "").strip() or str(resolved_data / "tls" / "key.pem"),
            tls_san=os.environ.get("CHAT_TLS_SAN", "DNS:localhost,IP:127.0.0.1").strip()
            or "DNS:localhost,IP:127.0.0.1",
            https_redirect=os.environ.get("CHAT_HTTPS_REDIRECT", "1").strip().lower()
            not in ("0", "false", "no", "off"),
        )


def _load_secret(data_dir: Path) -> bytes:
    """优先用 CHAT_SECRET；没有就生成并落盘，容器重启后登录态不失效。"""
    env_secret = os.environ.get("CHAT_SECRET", "").strip()
    if env_secret:
        return env_secret.encode("utf-8")
    secret_path = data_dir / ".secret"
    try:
        stored = secret_path.read_bytes().strip()
        if len(stored) >= 16:
            return stored
    except FileNotFoundError:
        pass
    generated = secrets.token_bytes(32)
    secret_path.write_bytes(generated)
    try:
        secret_path.chmod(0o600)
    except OSError:
        pass
    return generated
