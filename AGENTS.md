# AGENTS.md — FileToolWeb（融合版）项目约束与须知

给 AI 助手（agent）的快速上手指南：修改本项目代码前，请先读完本文件。

## 项目是什么

- 将原 **FileTool（WPF BOM 拣选）** 与 **code-box_detector（CZUR 高拍仪拍照识别）** 融合为一个本地 Flask 网页应用（两个 Tab：BOM 拣选归集 / 扫码识别）。
- 扫码识别链路：拍照（或上传图片）→ 转正 → YOLO 检测编码框 → CZUR 插件 OCR → 自动归集（查 BOM 写 Excel 整行 + 从资料库复制文件到所选供应商文件夹）。
- 交付目录：`C:\Users\L8053\Desktop\FileToolWeb`（桌面，用户实际运行的版本）。
- 开发副本：当前工作区 `...\FileTool - 副本\FileToolWeb`。**两处必须保持同步**。
- 启动方式：双击 `启动FileToolWeb.bat`（自动找空闲端口 + 打开浏览器）。**不要启动替代服务器**；修改后需重建/重启该 bat 生效。

## 硬性约束（违反会导致返工）

1. **不改动原项目的任何文件**：`src/`、`weights/` 等是从原项目复制来的，只允许最小必要修改（如错误文案），并需要在交付说明中注明改了什么。
2. **同步必须用显式目标路径**：`Copy-Item -Destination 目录` 会把带子路径的文件拍平到根目录（出过事故）。逐一指定目标文件路径，且改完随时做 MD5 一致性校验。
3. **沙箱**：workspace-write 只允许写工作区 `FileTool - 副本`；写桌面根目录/交付目录需要 danger-full-access escalation。测试路径只能放工作区内；真实设备测试目录必须**纯英文路径**。
4. **CZUR 插件对含中文的路径写文件会"静默假成功"**（error=0 但文件不落盘）。程序已自带检测（路径含中文时网页顶部红条警告 + README 说明）。

## 关键技术事实

- 物料编码格式：`A.AAAAA.NN.NN.NNNA`，**第 2 段允许字母数字混合**（如 `T.9I4QT.01.05.002B`）。严格正则见 `src/ocr.py::_STRICT`。
- CZUR 协议（`src/czur_client.py`）：指令 ws `ws://127.0.0.1:25014`，主头 9999、副头 10001、红外 10002；请求 `{id:N}` 响应 `id=N+1`；id=1 Initialize、id=9 OpenDevice、id=13 拍照存文件（color:2 灰度 quality:75）；error=13=无设备、error=50=图像未就绪。
- **拍照流程：每次新建连接**（用户明确要求回滚，勿再改回连接池/复用）。实测（RTX4060 本机）：稳态单拍约 5s（拍照 3s + 检测 0.6s + OCR 0.7s + 连接 0.3s）；**冷启动第一拍约 13s（CUDA 初始化 + Paddle 首次加载）——已由启动预热（`app.py:_warmup_backend`）移出按键时间轴**；插件 OCR 模式单拍约 11s（插件 OCR 本身 6.7s）。失败要给出清晰中文错误（检查 USB/电源/被占用）。
- **识别先行（v2）**：拍照/上传识别完成 → 主任务（`_job`）立即 done，前端马上显示编码/图片/耗时；归集在独立槽位 `_collect`（`/api/job/collect?token=…` 轮询）后台异步跑，token 绑定时序。**只有编码（或候选纠正后）命中 BOM 才自动归集（用户约定）；BOM 未匹配只提示、不归集**（可手动输入归集）。主任务 done 后按钮立即可用，可连续拍照，归集互不阻塞（collect 线程间有 `collect_service._collect_lock` 串行写 Excel/复制）。
- 启动预热：`app.py` 以 daemon 线程预热 `scanner_service._get_detector()`（YOLO+CUDA）与 `paddle_ocr._get_engine()`（PP-OCRv6），失败仅打印警告不影响使用。
- 超时收紧（防静默卡死）：`CZURClient(timeout=15)`，`_send` 可传单步 timeout；拍照 error=50 重试上限 5 次共 ≤7s（每次失败 log 进度）；文件落盘等待 0.25s×24 ≤6s。断言超时总等待上限约 13s，超时即报错提示检查设备，不再长时无响应。
- OCR 第二段歧义（I/1、O/0）：`src/ocr.py::clean_code_candidates` 生成候选，`app.py::_resolve_ocr_code` 用 BOM 已加载编码自动裁决，前端显示候选可点击选用。
- **OCR 引擎单例与"防重复加载"**（v2 关键提速）：`paddle_ocr.py` 用 `_LOCK` + `_READY_EVENT`（`threading.Event`）实现单例引擎；`wait_engine_ready(timeout)` 在引擎被预热线程加载时**阻塞等待就绪**（而非返回空让调用方重复触发完整加载）。`ocr.paddle_material_code` **只推理一次**（旧版 `for _attempt in (1,2)` 会在引擎未就绪时把每次完整加载 ×2 → 单拍 13s+ 的元凶之一）。测试用 `reset_engine()` 清单例。
- **~/.paddlex 损坏导致的 13s+ 根因与修复**（2026-08 实机诊断）：`C:\Users\L8053\.paddlex\official_models\PP-OCRv6_medium_rec`（识别模型目录）**权限损坏、文件不可读、无法联网重下、无管理员权限无法 takeown/icacls 修复**；而 `PP-OCRv6_medium_det`（检测）正常。结果：Paddle 引擎每次加载都 PermissionError → 每次拍照都重新完整加载（6.7s）→ 单拍 13s+。**修复**：`paddle_ocr.py::_LOCAL_CACHE` 指向 `交付目录/weights/paddlex_cache`，`_get_engine()` 用 `text_recognition_model_dir` 指向本地新下载的 rec 模型（绕开坏目录），并设 `PADDLE_PDX_CACHE_HOME`；同时在启动 bat 里 `set PADDLE_PDX_CACHE_HOME=%~dp0weights\paddlex_cache`。注意：**模型无法在沙箱隔离的 `FileTool - 副本` 路径下解压**（会写出 0 字节 / 假成功），必须用**系统原生 `tar -xf` 在交付目录（真实路径）解压**（python tarfile 在沙箱下写出被拦）。**若 Paddle 仍加载失败，`_get_engine` 自动回退 EasyOCR**（本机已装 `easyocr 1.7.2`，模型在 `~/.EasyOCR/model/`：craft_mlt_25k.pth + english_g2.pth，离线可用，实测热路径 0.06s，但准确度差——只作兜底不作主引擎）。
- **CPU 线程争用是 13~33s 跳变的真凶（已解决，勿删）**：本机是 **CPU 版 Paddle**（`paddle.device.is_compiled_with_cuda()`=False；PyPI 的 `paddlepaddle-gpu` 无 Python 3.13 wheel，装不了 GPU 版）。CPU 下 Paddle 识别本身仅 **3.0~3.5s**（干净图/独立进程），但**同一进程里 torch(YOLO) 与 paddle 都默认开满 20 个逻辑核并发跑时，严重争用 CPU，识别飙到 13~33s**。**解决**：`app.py` 顶部（导入任何 torch/paddle 前）设 `OMP/MKL/OPENBLAS/PADDLE_NUM_THREADS=8`（可被 `FILETOOL_CPU_THREADS` 覆盖），实测让同进程稳态识别稳定回 **~4s**。**切勿把识别和检测/归集并行挤 CPU**；单拍预期 ≈ 连接0.4+拍照3.2+检测0.6+识别4.0 ≈ 8.2s。若日后能换 Python 3.10/3.11 装 GPU 版 Paddle 可再提速到 0.1s。
- **RapidOCR 后端（v1.4.3，默认引擎，勿回退 paddle 作默认）**：`rapidocr-onnxruntime 1.2.3`，`src/rapid_ocr.py` 与 paddle_ocr 同构单例。**关键调参：`det_model_path=None, det_limit_side_len=320`（min 模式）**——rapidocr det 默认把输入短边放大到 736（116x423 的编码框 → ~2946x736 大图，CPU ~1.5s/页）；320 只放大 ~2.8×。**必须同时传 `det_model_path=None`**（update_det_params 要求 det_* 参数齐否则 KeyError）。模型随 pip 包自带（实际在 `~/.rapidocr/` 与包内 `models/`），**不依赖 weights/paddlex_cache（ACL 隐患自动消失）**；引擎首载 ~1s。实测 9 页理光件：**精确命中 7/9、0 错码**（paddle 仅 1/9 直读、其余靠候选纠 Z→2）。准确率 7/9 不受 det 档位影响（160/320/480 一致），但 160 档会把 p8 读成 MH21IC 错码、`det_limit_type='max'`（更快）会把 p6 读成 MH21IC——**只允许 320**。引擎选择在界面下拉框（rapid=默认/paddle/plugin），config `ocr_engine` 持久化。
- **RapidOCR GPU（已实测，RTX4060）**：装 `onnxruntime-gpu==1.24.1`（**勿升 1.29**——它要求机器没有的 CUDA 13；1.24.x 是 CUDA 12.x 匹配 torch 2.6 自带的 CUDA 12.4/cuDNN 9）。`rapid_ocr._ensure_cuda_dll_path()` 把 `torch\lib` 加进 DLL 搜索路径；monkeypatch `UpdateParameters.__call__` 修复 rapidocr 1.2.x 前缀 bug（`update_cls/rec_params` 只剥 model_path 前缀，`rec_use_cuda=True` 写进无效键、Cls/Rec 永远 CPU——2026-08-24 实锤 Det=True 而 Cls/Rec=False；故在参数更新后强制三段 use_cuda）。三处合起来 det/cls/rec 会话均为 `CUDAExecutionProvider`，**OCR 0.87s → ~0.13s/页（热）**，端到端扫描 9 页 ~12s(paddle)→~6.6s。无 CUDA 自动回落 CPU。
- **RapidOCR 设备选择（v1.4.5）**：顶栏「设备」下拉框（自动/GPU/CPU，存 `config.json.ocr_device`，默认 auto），仅 rapid 引擎生效（paddle/plugin 时前端禁用并保存 auto）。`src/rapid_ocr.set_device()` 设模块级 `_DEVICE`；`_get_engine` 按档构建：cpu=纯 CPU（不装 CUDA DLL/不打补丁）、gpu/auto=CUDA 优先失败回落 CPU；构建后按 rec 会话实际提供方写 `_EXTRA["device"]`（gpu/cpu），app.py 预热与顶栏展示「引擎就绪（RapidOCR…·GPU/CPU）」。`/api/config` POST 在 rapid 下会 `reset_engine()`+后台重建使切换立即生效。**勿在 src.rapid_ocr 里 import services.config_store**（会与 services/scanner_service → src.ocr → src.rapid_ocr 形成环），设备由 app.py 传入。
- **去尾匹配模式（v1.4.6）**：顶栏「去尾匹配」复选框，存 `config.json.collect_tail_strip`（默认 false）。开启后识别照常显示全码；`services/collect_service.tail_code()` 去掉末位修订字母（仅末位字母且前位数字时），`_collect_codes` 去尾匹配 BOM（精确命中优先）并**以 BOM 编码为准**：`ordered[i]` 快照为 BOM 码、Excel/资料库反馈/复制全用 BOM 码、日志「编码末位与 BOM 不一致，采用 BOM 编码」。自动归集门 `app._bom_matched_candidates`、PDF `finish_page`、`/api/library/search` 均去尾感知。仅 `collect_code`（拍照/上传/PDF/手动）生效，`collect_many`（BOM 列表批量）不受影响。资料库匹配是子串匹配（`c in nname`），去尾键也能命中全码文件名。
- 批量归集性能关键：一次遍历 BOM + 一次写 Excel（676 编码约 3 秒）。勿退回逐条读写（旧版 10+ 分钟）。
- `src/czur_capture.py` 的 `last_error`/错误文案有自定义补丁，改动要保留。
- .xls 需要 xlrd（本机未装、网络不可达）：优雅降级报错即可，勿依赖。

## 代码链路速查

- 一键拍照：前端 `/api/job/start` `type=capture` → `app._run_capture` → `services/scanner_service.capture_scan`（委托 `src.czur_capture.capture_and_detect`）→ `_finish_recognition`（阶段1：BOM 纠错→立即 done 返回编码；阶段2：BOM 命中则 `_start_background_collect` 后台归集，前端轮询 `/api/job/collect`）。
- 上传识别：`/api/recognize-upload` → `/api/job/start` `type=upload` → `_run_upload` → `scanner_service.recognize_image_file`。
- 批量归集：`collect_service.collect_many` → `_collect_codes`（一次遍历、一次写 Excel、资料库一次遍历建 map）。
- **PDF 未匹配页人工复核（v1.4.8，修复引号后重新发布）**：识别到但 BOM 未匹配的页，前端列表行下方出现改码输入框+「改后归集」按钮 → `POST /api/recollect`（复用 `collect_code`，去尾开关生效）。识别错/匹配不上的兜底入口：`scanned=true && bom_matched=false` 即待复核页。**前端 JS 字符串里嵌中文引号务必用「」或单引号，禁止英文双引号嵌套**（v1.4.8 首版因此整页 JS 崩溃、全站按钮无反应）。
- 供应商 JSON：`data/suppliers.json`；配置：`data/config.json`；BOM 模板在内存 `_bom`。

## 测试注意

- 模拟测试（FakeClient 替换 CZURClient/模型）可自由跑：验证连接次数、错误路径、候选生成等，无需真设备。
- 真实设备测试：插件状态不稳定（忽好忽坏），先探测 `netstat 25014`；测试目录必须纯英文 + danger-full-access；拍照需关闭 CZURScanner/Demo 等占用摄像头的程序。
- 测试脚本用后即删（`_xxx_test.py`），不留在交付目录。
- 改完代码：同步桌面 + MD5 校验 + 语法检查（`ast.parse`）+ 清理 `__pycache__`。
- **PDF 批量识别（v1.4）**：扫描件（每页一张大图，如 RICOH）必须抽嵌入原图 + 按 `page.rotation` 顺时针摆正，
  **不要**对扫描件做 300/400/600 dpi 升档重渲（实测 9 页理光件：抽原图与 300dpi 识别率同为 7/9，
  300dpi 更慢；失败 2 页是 YOLO 框到「工程编码」而非物料编码）。矢量 PDF 才走 300dpi 渲染。
  入口：`app._run_pdf_recognize` → `pdf_service.render_all_pages` → `pdf_batch.scan_pdf_pages`。
- **Paddle 裁剪倍率（v1.4.1）**：`ocr.paddle_material_code` 用 `paddle_crop_scale`，框够大（min≥56 且 max≥220）
  不再 `scale=2`。9 页扫描件 OCR 17s→12s，编码不变。禁止改回固定 scale=2；禁止对 PDF 开 YOLO/OCR 并行
  （CPU 争用红线）；禁止用纯 TextRecognition 替代 PaddleOCR.predict（中文标题干扰，准确率掉到 2/9）。