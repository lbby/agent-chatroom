"""下载并解压 Vosk 中文小模型到 models/（用于服务端离线语音识别）。"""
from __future__ import annotations

import urllib.request
import zipfile
from pathlib import Path

MODEL_NAME = "vosk-model-small-cn-0.22"
URL = f"https://alphacephei.com/vosk/models/{MODEL_NAME}.zip"


def main() -> None:
    root = Path(__file__).resolve().parent.parent
    models = root / "models"
    models.mkdir(exist_ok=True)
    target_dir = models / MODEL_NAME
    if target_dir.is_dir() and any(target_dir.iterdir()):
        print(f"模型已存在：{target_dir}")
        return
    archive = models / f"{MODEL_NAME}.zip"
    if not archive.exists() or archive.stat().st_size < 40_000_000:
        print(f"下载 {URL} ...")
        urllib.request.urlretrieve(URL, archive)
    with zipfile.ZipFile(archive) as zf:
        zf.extractall(models)
    archive.unlink()
    print(f"完成：{target_dir}")


if __name__ == "__main__":
    main()
