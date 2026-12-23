"""自签名 TLS 证书：让局域网 HTTP 页面也能进入浏览器安全上下文（浏览器只在 HTTPS/localhost 下开放麦克风）。"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path


class TlsUnavailable(RuntimeError):
    """无法生成或加载证书时抛出。"""


def ensure_self_signed_cert(
    cert_path: Path,
    key_path: Path,
    *,
    san: str,
    common_name: str = "agent-chatroom",
) -> tuple[Path, Path]:
    """证书不存在时用 openssl 生成自签名证书（含 SAN），已存在则直接复用。"""
    cert_path = Path(cert_path)
    key_path = Path(key_path)
    if cert_path.is_file() and key_path.is_file():
        return cert_path, key_path
    openssl = shutil.which("openssl")
    if not openssl and Path("/usr/bin/openssl").exists():
        openssl = "/usr/bin/openssl"
    if not openssl:
        raise TlsUnavailable("未找到 openssl，无法生成自签名证书")
    cert_path.parent.mkdir(parents=True, exist_ok=True)
    key_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        openssl,
        "req",
        "-x509",
        "-newkey",
        "rsa:2048",
        "-nodes",
        "-sha256",
        "-days",
        "3650",
        "-keyout",
        str(key_path),
        "-out",
        str(cert_path),
        "-subj",
        f"/CN={common_name}",
        "-addext",
        f"subjectAltName={san}",
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise TlsUnavailable(f"生成自签名证书失败：{exc}") from exc
    if proc.returncode != 0 or not cert_path.is_file() or not key_path.is_file():
        detail = (proc.stderr or proc.stdout or "").strip().splitlines()
        message = detail[-1] if detail else f"openssl 退出码 {proc.returncode}"
        raise TlsUnavailable(f"生成自签名证书失败：{message[:200]}")
    try:
        key_path.chmod(0o600)
    except OSError:
        pass
    return cert_path, key_path
