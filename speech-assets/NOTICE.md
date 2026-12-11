# 离线普通话语音识别

`vosk-model-small-cn-0.22/` 是 Alpha Cephei 发布的原版普通话小模型，`win-x64/` 是同一发布方 Vosk 0.3.45 Windows x64 wheel 中的四个原生动态库。本程序用 C API 调用识别器。模型及 Vosk API 均使用 Apache License 2.0，文本见 `licenses/Vosk-Apache-2.0.txt`。[模型清单](https://alphacephei.com/vosk/models) · [上游 API](https://github.com/alphacep/vosk-api/tree/v0.3.45) · [Windows wheel](https://pypi.org/project/vosk/0.3.45/#files)

Vosk 原生构建使用 Kaldi、OpenFst、OpenBLAS 0.3.20 和 CLAPACK 3.2.1（含 libf2c）。随包保留各项目的版权声明和许可。Vosk 中 SimpleJSON 的上游许可为 WTFPL。Windows 构建步骤、依赖源代码仓库及具体标签见发布方构建文件。[构建文件](https://github.com/alphacep/vosk-api/blob/v0.3.45/travis/Dockerfile.win) · [SimpleJSON 声明](https://github.com/alphacep/vosk-api/blob/v0.3.45/src/json.h)

MinGW 动态库 `libgcc_s_seh-1.dll`、`libstdc++-6.dll` 对应 GCC 10 的 GPLv3 与 GCC Runtime Library Exception，`libwinpthread-1.dll` 的许可见 `licenses/Winpthreads.txt`。运行时 DLL 按上游字节分发。[GCC 与运行时源代码](https://sources.debian.org/src/gcc-10/) · [MinGW 工具链构建源](https://sources.debian.org/src/gcc-mingw-w64/) · [MinGW-w64 与 Winpthreads 源代码](https://sources.debian.org/src/mingw-w64/)

开发者可以运行 `py -3.12 tools/runtime_speech.py` 离线核验权重、动态库和许可。传入 `--restore` 会按 `tools/runtime-speech-lock.json` 下载并核对固定归档，再重新生成资源目录。用户运行便携包时直接使用这些本地文件。
