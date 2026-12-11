# Super Agent Eye · 手势识别与指向交互

这个 Windows 视觉工作台用摄像头做手势识别。用户可以用食指指向纸面上的题目、桌上的实物或镜头中的地点，再用文字或普通话提问。工作台还提供工作计时。网页开发者可以单独使用手势 SDK，根据手部关键点判断用户指向了哪个目标。

Super Agent Eye uses hand gesture recognition to select a target by pointing. Its browser SDK turns MediaPipe hand landmarks into a pointing direction and matches it against target regions.

## 架构与设计

项目的设计分三层。底层从摄像头画面提取每只手的 21 个关键点，用食指的伸展程度和方向估计用户指向的位置。中间层划分工作、生活两个应用域。上层的四个场景各自决定如何解释指向结果，以及何时需要调用在线服务。

| 模块 | 职责 | 源码入口 |
| --- | --- | --- |
| 手势 SDK 与演示 | 浏览器内识别手部、计算指向、匹配目标框。独立 Go 启动器向本机程序提供最新手势状态 | [SDK](sdk/index.mjs) · [目标匹配](sdk/pointing.mjs) · [启动器](launcher/main.go) |
| 场景界面 | 处理相机取景、屏幕截取、选区调整、录音和导航交互 | [应用界面](app/index.html) · [画面采集](app/capture.mjs) |
| 本机服务 | FastAPI 调度问答、普通话转写、工作记录、百科检索与导航。密钥可从环境变量或 Windows 凭据管理器读取 | [服务入口](backend/main.py) · [凭据读取](backend/credentials.py) |
| 工作记录 | 定期估计在位状态，累计工作时长。用户可在一次监测开始时选择是否同时记录前台应用、文件和网站活动 | [监测逻辑](worktime/monitor.py) · [计时规则](worktime/ledger.py) |
| 百科检索 | 将选区编码为图像向量，在本机参考图库或已配置的远端图库检索。独立百科服务可连接外部向量库和视觉服务 | [本机检索](backend/encyclopedia.py) · [独立服务](encyclopedia_service/app.py) |

## 所用模型与服务

| 模型或服务 | 在项目中的用途 | 执行位置与条件 |
| --- | --- | --- |
| MediaPipe Hand Landmarker | 检测手部关键点。SDK 再用几何规则计算指向 | 浏览器本地，需要手部模型和 WebAssembly 运行文件 |
| YOLOv9-N Wholebody34 | 检测头部及眼部观测，用于工作计时的在位判定 | 本机，需要头部 ONNX 模型和摄像头 |
| Vosk `vosk-model-small-cn-0.22` | 将普通话录音转成可编辑文本 | 本机，需要 Vosk 运行库、模型和麦克风 |
| 量化 CLIP ViT-B/32 | 将实物选区编码为 512 维向量，检索相似参考图 | 本机编码，需要视觉 ONNX 权重。原交付包的参考图库覆盖 200 类，每类 10 张 |
| DeepSeek Flash、Pro | 问答默认使用 `deepseek-flash`，可选 `deepseek-v4-pro`。选择 Pro 并提交图像时，先用 Flash 读取图像，再由 Pro 根据文字材料回答 | DeepSeek 在线接口，需要用户配置密钥。这里列的是源码中的模型标识，可用性取决于服务端 |
| 高德 Web 服务 | 搜索地点并规划步行路线，实景界面按方位显示候选地点 | 在线地图接口，需要高德 Web 服务密钥 |

问答模型映射和图文调用顺序见 [DeepSeek 适配器](backend/deepseek.py)，图像编码见 [百科编码器](backend/encyclopedia_encoder.py)。

## Skills 与场景能力

本项目将能力实现为普通 JS 和 Python 模块。交付包中未发现采用 `SKILL.md` 格式的独立 Agent Skill。四个场景的交互与数据流如下。

| 场景 | 输入与处理 | 输出 |
| --- | --- | --- |
| 题目解答 | 定格纸面或屏幕，手动选区或在线识别题号，再提交问题。在线识别题号会发送整张定格图，选择题目后可仅发送选区 | 指定题目的答案 |
| 工作总结 | 本机从相邻采样的头部和眼部观测估计在位时间，按用户当次授权汇总前台活动 | 当日工作时长、活动排序和休息提醒 |
| 万物百科 | 指向实物，确认或微调选区后检索图库。远端向量检索传送向量与模型版本。需要在线视觉识别时可在预览界面核对并遮盖选区，确认后再发送 | 候选物品、识别结果或针对该物品的回答 |
| 步行导航 | 通过定位或手选起点，输入或口述目的地。地图服务提供路线，摄像头界面支持指向附近地点 | 步行距离、时间和逐步指引 |

## 在 Windows 上启动桌面工作台

原交付版面向 Windows 10/11 x64。源码仓库保留了桌面启动器、场景实现和资源准备脚本。首次准备需要联网，以下命令在仓库根目录的 PowerShell 中运行，使用已安装的 Python 3.12 和 Windows Python 启动器 `py`。

```powershell
py -3.12 tools/runtime.py
py -3.12 tools/fetch-assets.py --restore
py -3.12 tools/runtime_speech.py --restore
```

- 第一步按锁文件下载并校验嵌入式 Python 和 Windows 依赖，将解释器放入 `runtime-assets/windows-x64/`。[桌面依赖清单](tools/runtime-lock.json)
- 第二步恢复 `vendor/mediapipe/` 中的手部模型、浏览器运行时和许可证。[手势资源脚本](tools/fetch-assets.py)
- 第三步恢复 `speech-assets/` 中的 Vosk 中文模型、Windows 动态库及许可，供普通话输入使用。[语音依赖清单](tools/runtime-speech-lock.json) · [语音组件说明](speech-assets/NOTICE.md)

随后运行以下命令打开浏览器。在默认设置下，桌面界面位于 `http://127.0.0.1:8766/app/`。使用后运行 `.\Stop.cmd` 退出本机服务。[启动脚本](Start.cmd) · [停止脚本](Stop.cmd)

```powershell
.\Start.cmd
```

**各场景的附加资源**

| 场景 | 需自行准备的资源 | 放置位置或配置方式 |
| --- | --- | --- |
| 工作计时 | 从模型作者发布页获取 YOLOv9-N Wholebody34 的 ONNX 文件，或从获准使用的原包取出同一文件 | 保存为 `worktime/models/head.onnx`，校验值见下表 |
| 本地百科 | 取得指定版本的 CLIP 视觉 ONNX 模型，以及获准使用的参考图向量索引。索引必须与模型版本和预处理方式匹配 | 将模型放入 `vendor/clip/vision_model_quantized.onnx`，将原包索引或格式兼容的自建索引放入 `catalog/manifest.jsonl`。索引读取逻辑见 [参考图库检索器](encyclopedia_service/catalog.py) |
| 在线问答、导航 | 使用自己的 DeepSeek 密钥或高德 Web 服务密钥 | 在启动服务的环境中分别设置 `DEEPSEEK_API_KEY`、`AMAP_WEB_SERVICE_KEY`，也可使用 Windows 凭据管理器。[凭据读取方式](backend/credentials.py) |

仓库不分发模型权重、参考照片、索引或 Windows 程序包。下列两个权重无法通过上面的锁文件恢复，表中摘要已与原包内的模型文件逐项核对。下载后可用 PowerShell 的 `Get-FileHash -Algorithm SHA256` 检查本机文件。

| 权重 | SHA-256 | 原包记录的来源和许可 |
| --- | --- | --- |
| `head.onnx` | `a5ece478fc918787258afccd0b313e54319f8f39aeb1ceca11f27dbd269e78bc` | [作者发布的指定权重](https://github.com/PINTO0309/High-Angle_Robust_Fast_FaceAlignment/releases/download/weights/yolov9_n_wholebody34_0100_1x3x640x640.onnx) · [作者许可说明](https://github.com/PINTO0309/High-Angle_Robust_Fast_FaceAlignment#license) |
| `vision_model_quantized.onnx` | `583fd1110a514667812fee7d684952aaf82a99b959760c8d7dca7e0ab9839299` | [Xenova 固定版本的模型文件](https://huggingface.co/Xenova/clip-vit-base-patch32/blob/6b7c523703ae26e39be4b03774966f8571c7f523/onnx/vision_model_quantized.onnx) · [CLIP MIT 许可](https://github.com/openai/CLIP/blob/a1d071733d7111c9c014f024669f959182114e33/LICENSE) |

独立百科服务使用自己的 Python 环境，依赖见 [服务依赖清单](encyclopedia_service/requirements.txt)。上述桌面启动路径、脚本引用和模型摘要经静态核对。此版本尚未实测远端下载、整机启动、摄像头、麦克风和在线接口。

## 单独体验手势识别

在仓库根目录准备 Python 3.8 或更高版本、Go 1.23 或更高版本和支持摄像头的浏览器。以下为源码提供的手势演示入口。资源恢复步骤会联网下载工具中固定版本的 MediaPipe 文件，并按内置校验值验证。

```sh
python tools/fetch-assets.py --restore
go run ./launcher -root .
```

允许浏览器访问摄像头后，演示页会显示手部关键点和指向命中。查看几何规则和 SDK 生命周期的测试可使用支持 `node:test` 的 Node.js。

```sh
node --test tests/sdk-pointing.mjs tests/sdk-lifecycle.mjs
```

