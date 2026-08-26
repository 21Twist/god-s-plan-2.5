# 更新日志 (Changelog)

本项目所有重要改动按时间倒序列于此文件。格式遵循 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.0.0/)，
版本号语义遵循 [语义化版本](https://semver.org/lang/zh-CN/)。

本文件会随每次版本发布同步更新；GitHub 上可在仓库首页点开本文件，或在右侧「Releases / Commits」查看单次提交明细。

---

## [v1.4.9] - 2026-08-25

### 🔧 YOLO 检测设备自动选择（支持无独显的 CPU 电脑）

- **背景**：打包部署给新电脑（含核显/无独显机型）时发现 `src/yolo_utils/inference.py`
  检测器默认 `device="0"`（硬编码 CUDA 显卡）——无 NVIDIA 显卡的机器首次检测会报
  CUDA 错误、识别失败；本机因一直有 RTX 显卡从未暴露此问题。
- **修改**：默认设备改为「有 NVIDIA 独显用 CUDA("0")，否则自动用 CPU」
  （`_DEFAULT_DEVICE = "0" if torch.cuda.is_available() else "cpu"`），
  拍照 / 上传 / PDF 检测统一受益；有独显机器行为与之前完全一致。
- **验证**：CPU 与 GPU 对齐测试（同一转正图）：两者均检出 2 框，
  conf 0.784/0.588 完全一致；离线安装包在全新 venv 里 CPU 检测同样通过。

### 📦 打包部署支持（新电脑离线一键装）

- `requirements.txt` 补 `rapidocr-onnxruntime==1.2.3`（此前缺失会导致离线安装缺默认引擎）；
- 新增《部署说明-新电脑.md》与《安装依赖.bat》（GPU/CPU 二选一安装）;
- 新电脑安装流程：`安装依赖.bat` → `启动FileToolWeb.bat`（见 README「运行」）。

## [v1.4.8] - 2026-08-25（修复后重新发布）

> 首版 v1.4.8（提交 d639227）曾因 `renderPdfSummary` 里中文提示用了英文双引号
> 嵌在英文双引号字符串中，导致整段前端 JS 语法错误、全站按钮点击无反应，
> 已回退（f1d8482）。本版修复该引号问题（改用「」中文角括号）后重新发布。

### 🔍 PDF 未匹配页"人工复核 + 改后归集"（识别错/匹配不上的兜底）

- **背景**：PDF 某页识别出编码但 BOM 匹配不上时（如 OCR 把第 1/3/4/5 段读错，
  不在 1↔I/0↔O/2↔Z 候选表与去尾模式覆盖范围内），此前只标「⚠️ 未匹配」静默落空。
- **新增**：识别到但 BOM 未匹配的页，列表行下方出现**改码输入框 + 「改后归集」按钮**
  （输入框预填识别出的编码，回车等同点击）：
  - 人工对照图纸/标注图把编码改对 → 点击 → 复用现有归集链路（`/api/recollect`，
    与手动输入归集 `collect_code` 同一入口，去尾开关同样生效）；
  - 改对并命中 → 显示「已按 BOM 归集：编码（Excel 新增行数/复制文件数）」；
  - 仍不匹配 → 提示「BOM 仍无匹配」，Excel 不动（v1.4.7 规则保持）；
  - 汇总行新增「⚠️ N 页待人工复核」提示，未匹配页徽标显示「待复核」。
- **适用**：PDF 批量识别链路的未匹配页；拍照/上传单图本就显示候选可人工点击选用。

## [v1.4.7] - 2026-08-25

### ✂️ 供应商 Excel 只写 BOM 能匹配到的行（去掉"未匹配也写入"）

- **行为变更**：归集写供应商 Excel 时，不再把"BOM 未匹配"的编码以"仅编码"行写入；
  **只有 BOM 能匹配到的编码才会写入完整整行**（数据以 BOM 行为准）。
- 未匹配编码照常提示"未匹配、不自动归集"，可手动输入后归集；不影响资料库文件
  复制（复制仍以命中 BOM/资料库的文件为准）。
- 涉及：`collect_service._collect_codes` 第 8 步（Excel 追加项改仅 `ordered_rows`）。
  `excel_code_only` 返回字段保留（恒为 0），前端「× 行仅编码」提示不再出现。

## [v1.4.6] - 2026-08-25

### 🎛️ 新增「去尾匹配」模式（末位修订字母人工易错，检索以 BOM 编码为准）

- **背景**：部分图纸上的物料编码末位大写字母（修订字母）存在人工录入错误，
  与公司数据库（BOM）编码最后一位不一致。
- **开关**：顶栏「去尾匹配」复选框（存 `data/config.json` 的 `collect_tail_strip`，
  默认关）。开启后：
  - **识别照常**：显示完整编码（含末位字母），不做任何改动；
  - **检索去尾**：查 BOM/资料库时忽略末位字母（仅当末位是字母且前一位是数字时去掉），
    编码本身精确命中仍优先（末位一致时行为不变）；
  - **以 BOM 为准**：命中后 Excel 写入、资料库文件反馈/复制全部使用 **BOM 里的编码**，
    日志打「编码末位与 BOM 不一致，采用 BOM 编码: X → Y」；
  - 未命中 BOM 时照旧提示未匹配、不自动归集（可手动输入）。
- **覆盖入口**：拍照 / 上传单图 / PDF 批量 / 手动输入归集（`collect_code` 单点接入），
  "是否命中 BOM"判定（自动归集门）与资料库预览搜索同步去尾。
- **防误伤**：BOM 列表页的批量归集（`collect_many`）不受影响（编码本就来自 BOM）；
  去尾仅作用于"外部输入/识别"的编码。末位不是字母或前位不是数字的编码原样处理。

## [v1.4.5] - 2026-08-25

### 🎛️ RapidOCR 计算设备可选：自动 / GPU / CPU（界面下拉框）

- **背景**：RapidOCR 之前是"CUDA 优先、失败自动回落 CPU"，但别人电脑（无独显、
  仅核显 i5）装好后仍需依赖自动检测。
- **改动**：
  1. 顶栏新增「设备」下拉框：**自动**（默认，CUDA 优先失败回落 CPU）/ **GPU**（优先
     CUDA）/ **CPU**（纯 CPU，完全不碰 CUDA），仅 RapidOCR 生效（换 PaddleOCR/插件
     OCR 时自动禁用、保存为 auto）。
  2. 选择持久化到 `data/config.json` 的 `ocr_device`，**保存后立即生效**：后台重建
     引擎单例（`src/rapid_ocr.set_device` + `reset_engine` + 重建线程），无需重启。
  3. `src/rapid_ocr` 构建后按 rec 会话实际提供方记录 `_EXTRA["device"]`（gpu/cpu），
     顶栏「引擎就绪」实时显示 **RapidOCR（onnxruntime·GPU/CPU）**；机器无 CUDA 库时
     即使选 GPU 也会如实回落显示 CPU，不影响使用。
- **验证**（本机 RTX4060）：cpu 档 `['CPUExecutionProvider']`；gpu/auto 档
  `['CUDAExecutionProvider','CPUExecutionProvider']`；热调用 28ms/次；切换即生效。

## [v1.4.4] - 2026-08-24

### 🎯 显示一致性：PDF 批量回填 BOM 裁决后的编码

- **现象**：PDF 列表大字/归集汇总显示 OCR 直读清洗后的文本（如 `T.MH21C...`，I 被读成 1），
  而"已匹配"徽标按「识别文本 **或** 歧义候选命中 BOM」判定（候选 `MH2IC` 命中）——看着矛盾。
  数据层本无错：归集时 `collect_service` 候选自动纠正（日志打「编码已按候选自动纠正」），
  Excel/复制落库均为 `MH2IC`。
- **修复**：`app.py::finish_page` 在候选命中 BOM 时把 `res["code"]` 回填为裁决后的编码
  （与拍照/上传流程 `_resolve_ocr_code` 一致），日志打「编码已按 BOM 自动纠正: X → Y」；
  列表大字、已匹配徽标、归集汇总编码三者一致显示 `MH2IC`。

## [v1.4.3] - 2026-08-24

### 🚀 新增 RapidOCR (onnxruntime) 识别后端并设为默认（阶段三落地）

**背景**：用户实测 9 页理光扫描件识别 19s+。排查结论：
- 应用确实在跑 PaddleOCR（CPU 版，Py3.13 无 GPU wheel）：扫描阶段 ~12s/9页（1.33s/页，
  其中 rec ~0.9s/页）+ 渲染 ~3-4s + 冷启动引擎加载 ~6s → 19s+ 属实，非异常。
- **信息更正**：v1.4.1/1.4.2 日志/CHANGELOG 里的 "OCR 9 页 ~4s" 实为 **EasyOCR 兜底** 数据——
  08-24 发现 `weights/paddlex_cache/.../PP-OCRv6_medium_rec/inference.yml` ACL 只有
  SYSTEM/管理员，探针进程（非管理员令牌）读不了 → paddle 加载失败静默回退 EasyOCR，
  而 `scanner_service` 日志标签写死 "PaddleOCR" 未暴露；用户应用因以管理员权限运行
  一直是真 paddle。真实 paddle 扫描即 ~12s。
- Paddle 模型缓存 ACL 权限是悬空隐患（普通权限重启应用会静默回退 EasyOCR）。

**改动**：
1. 新增 `src/rapid_ocr.py`：与 `paddle_ocr.py` 同构的引擎单例（模块级锁 + 就绪事件 +
   engine_state），后端 `rapidocr-onnxruntime 1.2.3`（onnxruntime 1.28 已装，模型随包自带）。
   - 关键调参（实测定稿）：`det_limit_side_len=320`（默认 min 模式放大到 736 会把
     116x423 裁剪框放大成 ~2946x736 大图、CPU ~1.5s/页；320 只放大 ~2.8×）；
     `det_model_path=None` 必需（rapidocr 的 update_det_params 对任何 det_* 参数都要求该键）；
     `use_cuda + det/cls/rec_use_cuda`：本机已装 onnxruntime-gpu（Py3.13 有 wheel，
     paddle GPU 没有此路），CUDA 库齐备时自动走 GPU（每页几十 ms），否则自动回退 CPU。
2. `src/ocr.py`：新增 `rapid_material_code`（与 paddle_material_code 同构，共享
   `_prepare_crop` 裁剪/倍率逻辑）；候选/BOM 裁决机制引擎无关，无需改动。
3. `scanner_service._ocr_with_plugin`、`src/czur_capture.capture_and_detect`：新增 rapid 分支
   （拍照 / 上传单图 / PDF 批量三路全通）。
4. `app.py`：启动预热按配置引擎加载（rapid 或 paddle），状态/日志按实际引擎显示。
5. `services/config_store.py`：默认引擎改为 rapid；前端顶栏下拉框新增
   RapidOCR（onnxruntime）选项，识别引擎可随时切换（新任务生效）。
6. `AGENTS.md`：记录 rapid 后端知识点。

**验证**（9 页理光件，同一 YOLO 检测管线，2026-08-24 实测定稿）：

| 判定 | PaddleOCR（应用内实测） | RapidOCR CPU | RapidOCR GPU（onnxruntime-gpu） |
|------|:---:|:---:|:---:|
| 精确命中 | 1/9（其余 6 页靠候选 BOM 裁决） | **7/9** | **7/9（同模型，结果一致）** |
| 错码 | 0/9 | 0/9 | 0/9 |
| 未识别（p1/p2 工程编码，约定） | 2/9 | 2/9 | 2/9 |
| OCR 单页（排除管线） | ~0.9s | ~0.87s | **~0.13s（热态，首调含 CUDA 预热 ~1s）** |
| 端到端扫描 9 页 | ~12s（应用内计时） | ~11.7s | **~6.6s**（管线固有 ~0.6s/页） |
| 引擎首载 | ~6s | ~1s | ~1s |

- rapid 把 '2' 直读成 `T.MH2IC`（paddle 全部读 Z 靠候选纠）、p3 尾字符直读 `A`；
  精确命中率从 1/9 提升到 7/9，BOM 自动归集更可靠、人工干预更少。
- 模型不依赖 `weights/paddlex_cache`——Paddle 缓存 ACL 隐患随默认引擎切换消失。
- **GPU 加速已实测生效**（RTX4060）：`onnxruntime-gpu 1.24.1`（CUDA 12.x，勿装 1.29，
  那版要 CUDA 13 库）+ `src/rapid_ocr._ensure_cuda_dll_path()` 复用 torch 自带的
  CUDA 12.4/cuDNN 9 DLL（`torch\lib` 加入搜索路径）；另 monkeypatch 修复 rapidocr
  `update_cls/rec_params` 前缀 bug（只写无效键，Cls/Rec 永远 CPU）——三处合起来
  det/cls/rec 会话全部 `CUDAExecutionProvider`，OCR 0.87s → ~0.13s/页。
  CPU 机器无 onnxruntime-gpu 时自动回落 CPU，不影响使用。

## [v1.4.2] - 2026-08-24

### 🎯 修复：OCR 物料编码候选歧义（2↔Z、I↔T）+ 清洗窗口取最小修正代价

**背景**：08-24 对 9 页理光扫描件（`20260820050657318.pdf`）做逐页基准回归时发现
（基线 r1/r2 各 2 轮，确定性一致）：0 页编码正确、0 个候选——
- p3 被读成 `Y.TLEED.50.20.104I`：滑动窗口"首过即取"导致对齐错位；
- p4-p9 被读成 `T.MHZIC/T.MHZTC…`：rec 把图上 '2' 稳定读成 'Z'，p7 还把 'I' 读成 'T'，
  且候选列表为空，BOM 二次裁决无从纠起 → 全部需人工改。

**改动**（`src/ocr.py`，最小必要，已注明）：
1. `clean_code`：不再返回"第一个通过格式校验的窗口"，改取**修正代价最小**的窗口
   （同分取更早）→ p3 正确对齐出 `T.LEEDS.02.01.041A`，消除 `Y.TLEED…` 型错位。
2. `_SECOND_AMBIG` 新增 `2↔Z`、`I↔T`：`clean_code_candidates` 相应生成候选
   （如 `T.MHZIC.01.05.001A → T.MH2IC.01.05.001A`），由 `app._resolve_ocr_code`
   用 BOM 已知编码自动裁决；base 直读绝不强改（宁缺毋滥不变），候选以 base 打头、顺序稳定。
3. 候选数量受歧义位约束（实测 ≤4 个/页），无性能影响。

**验证**（修复后 rfix4 基准，与 rfix1/2 逐页一致 = 确定性）：

| 判定 | 修复前(r1/r2/rfresh1) | 修复后(rfix4) |
|------|:---:|:---:|
| 精确命中 | 0/9 | 1/9（p3 `T.LEEDS.02.01.041A`）|
| 候选+BOM 命中 | 0/9 | **6/9**（p4-p9 全部经候选自动纠正落库）|
| 错码 | 7/9 | 0/9 |
| 未识别（p1/p2 工程编码，约定视为未识别）| 2/9 | 2/9 |

- OCR 9 页总耗时不变（**~4s**，v1.4.1 的 scale=1 倍率策略保持）。
- 交叉验证（`_probe_easy.py` / `_probe_scale.py`，独立引擎 + 多倍率）：
  EasyOCR 对 p4 同样读 `MHZIC`（两引擎一致 → 该扫描件字形对 rec 确为 Z 形，
  只能靠候选纠）；对 p7 读 `MHZIC`（证明字形是 I，I→T 是 rec 低分辨率误读，
  同裁剪在 scale≥2 下 paddle 也能读对 → 更印证是引擎/缩放问题，无需改全局倍率）。

---

## [v1.4.1] - 2026-08-21

### 🚀 PDF / PaddleOCR 提速（大框不再 2 倍放大）

9 页理光扫描件实测约 **20.6s**，分阶段：OCR **~17s（77%）**、YOLO ~3.4s、其余 <1.2s。
编码框本身已够大（扫描件 ~280×70、高拍仪 ~620×140），`crop_region(scale=2)` 是白放大。

`src/ocr.py::paddle_material_code` 改为自适应倍率：框 `min≥56 且 max≥220` 时 `scale=1`，否则仍放大。
同 9 页、编码完全一致，OCR 从 ~17s 降到 ~12s，整份 PDF 预计 **~16s**（约快 20%）。

**否决（本机 CPU 版 Paddle，勿再试）**：
- 纯 `TextRecognition` / 裁掉左侧中文：快到 ~5s 但不准（2/9），中文标题干扰整行识别。
- YOLO 与 OCR 并行：违反 CPU 线程争用红线，识别会再飙到 13s+。
- 400/600 dpi 升档：扫描件无效，只更慢。
- 换 GPU Paddle：需 Python 3.10/3.11 新环境，本次不做。

---

## [v1.4.0] - 2026-08-21

### ✨ 新增：PDF 图纸批量识别（上传多页图纸 PDF，逐页识别并可视化结果）

**功能**：上传多张物料图纸扫描成的 PDF（常用几十页），程序逐页渲染为高清图，
复用「转正 → YOLO 检测 → PaddleOCR 识别 → BOM 匹配」管线识别每页图纸的物料编码，
结果**按 PDF 页面顺序从上到下**列出，每页显示可视化图标与识别状态：

| 图标 | 含义 |
|:---:|------|
| ✅ | 识别出编码 且 **命中 BOM**（自动归集）|
| ⚠️ | 识别出编码 但 **BOM 未匹配**（只标记，不归集）|
| ❌ | 该页**未识别到编码**（或处理异常）|

每行显示：页码、识别编码、置信度、匹配状态，点击「查看」可打开该页**检测标注大图**预览。

**归集策略**（与一键拍照一致）：识别编码（含候选）命中 BOM 才自动后台归集，未命中只标记、可手动归集。

**新增文件**：
- `services/pdf_service.py`：扫描件优先抽嵌入原图（按页旋转摆正），矢量页才 300dpi 渲染
- `services/pdf_batch.py`：逐页扫描（转正+检测+OCR+BOM 匹配），每页完成实时回调刷新进度
- `app.py`：新增 `_pdf_job` 独立槽位 + `/api/recognize-pdf`（上传并启动）+ `/api/pdf/progress`（逐页进度轮询）
- `templates/index.html`：PDF 上传区、进度条、结果列表（✅/⚠️/❌ 图标）、大图预览 lightbox

**实测校准**（理光 RICOH MP 3554 扫描件 `20260820050657318.pdf`，9 页 A4 位图，嵌入图 2340×1654 / ~200dpi，页旋转 270°）：

| 策略 | 物料编码识别 | 耗时 |
|------|:---:|:---:|
| 抽原图（推荐） | **7/9** | 约 16s |
| 300dpi 重渲 | 7/9（编码完全一致） | 约 24s |

- 升档 400/600 **无效**：扫描件清晰度受源图限制，插值放大只变慢不变准，故默认不开。
- 失败 2 页（p1/p2）不是糊：YOLO 最高置信框落在「工程编码：JG01-T02-006A / JG01-T01-001B」，
  物料编码格为空或未检出；OCR 已正确读出工程编码，但不符合 `A.AAAAA.NN.NN.NNNA`，按约定视为未识别。
- 成功页编码：`T.LEEDS.02.01.041A`、`T.MH2IC.01.05.{001,004,012,013,015,017}A`。

**依赖**：需要安装 `pymupdf`（PyMuPDF）：
```
pip install pymupdf
```

---

## [v1.3.0] - 2026-08-21

### 🚀 修复：识别耗时 13s+ 并提速（重大性能修复）

**问题背景**：一键拍照识别从理论上「约 5 秒」实际却经常跑到 **13 秒以上甚至 18~33 秒**，
严重影响办公效率。

**根因（两个叠加强干扰）**：

1. `~/.paddlex` 识别模型缓存损坏/无权限 → PaddleOCR 每次加载都失败重来。
2. **CPU 线程争用（主因）**：本机为 CPU 版 PaddlePaddle，YOLO(torch) 与 PaddleOCR 同进程
   并发时都抢满全部 20 个逻辑核，互相争用把识别从 ~3 秒拖到 13~33 秒不可控。

**改动**：

- `app.py`：启动时固定 CPU 线程数 `OMP/MKL/OPENBLAS/PADDLE_NUM_THREADS=8`
  （可用环境变量 `FILETOOL_CPU_THREADS` 覆盖），消除线程争用 → 稳态单拍约 **8 秒**、不复跳。
- `src/paddle_ocr.py`：引擎单例 + `wait_engine_ready` 就绪等待（不再重复完整加载）；
  本地模型缓存优先（`weights/paddlex_cache`）绕开损坏的 `~/.paddlex`；
  引擎加载失败时**自动回退 EasyOCR**（本机离线可用）。
- `src/ocr.py`：`paddle_material_code` 先触发引擎加载再等待，消除「空等 12 秒 + 重复加载」。
- `templates/index.html`：顶栏显示实际识别引擎（paddle / easyocr）、各阶段耗时、归集完成提示。

**性能对比**：

| 阶段 | 修复前(实测) | 修复后(预期稳态) |
|------|:---:|:---:|
| 连接 | 0.4s | 0.4s |
| 拍照 | 3.2s | 3.2s |
| 检测 | 0.6s | 0.6s |
| 识别 | **13.5s+** | **~4.0s** |
| **单拍总计** | **~18.8s** | **~8.2s** |

> 说明：本机 pip 安装的是 **CPU 版 PaddlePaddle**（PyPI 的 `paddlepaddle-gpu` 尚无
> Python 3.13 wheel）。识别因此约需 4 秒。若要进一步降至毫秒级，需换 Python 3.10/3.11
> 环境安装 GPU 版 Paddle（届时代码无需改动，见 `AGENTS.md` 备注）。

### 🗂️ 其他
- `.gitignore`：新增 `weights/paddlex_cache/`，避免 76MB OCR 模型权重入库。

---

## [v1.2.0] - 2026-08-19

### ✨ 候选纠正扩展到资料库文件名
- 识别出的编码及其候选在 **BOM 和资料库文件名均无匹配** 时，自动按资料库文件纠正为正确编码，
  提高自动归集命中率。

---

## [v1.1.0] - 2026-08-19

### ✨ 接入 PaddleOCR 本地识别引擎（默认）
- 默认识别引擎从「CZUR 插件 OCR」切换为 **PaddleOCR（本地，无需插件）**，
  可在页面顶部切换回「CZUR 插件 OCR」。
- 上传图片识别在 PaddleOCR 模式下无需 CZUR 插件即可使用。

---

## [v1.0.0] - 2026-08-19

### 🎉 首发：融合版 FileToolWeb
- 融合原 **FileTool（WPF BOM 拣选）** 与 **code-box_detector（CZUR 一键拍照识别）**。
- **Tab 1 BOM 拣选**：解析 xlsx/xls，勾选编码 → 归集到所选供应商（写 Excel 整行 + 从资料库复制文件）。
- **Tab 2 扫码识别**：拍照 → 转正 → YOLO 检测编码框 → OCR → 自动归集。
- **识别先行**：识别完成立即显示编码，归集后台异步续跑，可连续拍照。
- **按 BOM 匹配归集**：编码（或候选纠正后）命中 BOM 才自动归集，未命中只提示不归集。
- **启动预热**：后台预加载识别引擎，首次拍照不卡引擎加载。
- **耗时透明**：页面逐阶段显示耗时（连接/拍照/检测/识别）。
- **物料编码格式**：`A.AAAAA.NN.NN.NNNA`（第 2 段允许字母数字混合）。
- 支持上传图片识别、手动修正编码后重新归集、原图/标注图显示、文件清单与复制结果。
