# 离线语音识别模型

`chatroom/stt.py` 使用 Vosk 小模型做中文离线语音识别，Docker 镜像会把本目录打进 `/app/models`。

- 模型：`vosk-model-small-cn-0.22`（约 42 MB，Apache-2.0）
- 来源：https://alphacephei.com/vosk/models
- 下载：`python scripts/download_stt_model.py`（下载并解压到 `models/vosk-model-small-cn-0.22/`）
- 可用环境变量 `CHAT_STT_MODEL` 指定其他模型目录；模型缺失时仅语音输入按钮隐藏，其余功能正常。
