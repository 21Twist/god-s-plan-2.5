# 更新日志 (Changelog)

本项目所有重要改动按时间倒序列于此文件。格式遵循 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.0.0/)，
版本号语义遵循 [语义化版本](https://semver.org/lang/zh-CN/)。

本文件会随每次版本发布同步更新；GitHub 上可在仓库首页点开本文件，或在右侧「Releases / Commits」查看单次提交明细。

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
