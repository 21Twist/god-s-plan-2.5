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
- **拍照流程：每次新建连接**（用户明确要求回滚，勿再改回连接池/复用）。首次约 6~10s（含握手+模型加载），后续 6s 左右。失败要给出清晰中文错误（检查 USB/电源/被占用）。
- OCR 第二段歧义（I/1、O/0）：`src/ocr.py::clean_code_candidates` 生成候选，`app.py::_resolve_ocr_code` 用 BOM 已加载编码自动裁决，前端显示候选可点击选用。
- **OCR 引擎可切换**（`data/config.json` 的 `ocr_engine`，前端顶栏下拉）：`paddle`（默认，本地 PaddleOCR，`src/paddle_ocr.py` 模块级单例 + 首次调用竞态自动重试，模型缓存于 `~/.paddlex`）或 `plugin`（CZUR 插件 OCR）。拍照始终走插件；上传识别在 paddle 模式下不需要插件在线。
- 批量归集性能关键：一次遍历 BOM + 一次写 Excel（676 编码约 3 秒）。勿退回逐条读写（旧版 10+ 分钟）。
- `src/czur_capture.py` 的 `last_error`/错误文案有自定义补丁，改动要保留。
- .xls 需要 xlrd（本机未装、网络不可达）：优雅降级报错即可，勿依赖。

## 代码链路速查

- 一键拍照：前端 `/api/job/start` `type=capture` → `app._run_capture` → `services/scanner_service.capture_scan`（委托 `src.czur_capture.capture_and_detect`）→ `_finish_recognition`（BOM 纠错 → `collect_service.collect_code`）。
- 上传识别：`/api/recognize-upload` → `/api/job/start` `type=upload` → `_run_upload` → `scanner_service.recognize_image_file`。
- 批量归集：`collect_service.collect_many` → `_collect_codes`（一次遍历、一次写 Excel、资料库一次遍历建 map）。
- 供应商 JSON：`data/suppliers.json`；配置：`data/config.json`；BOM 模板在内存 `_bom`。

## 测试注意

- 模拟测试（FakeClient 替换 CZURClient/模型）可自由跑：验证连接次数、错误路径、候选生成等，无需真设备。
- 真实设备测试：插件状态不稳定（忽好忽坏），先探测 `netstat 25014`；测试目录必须纯英文 + danger-full-access；拍照需关闭 CZURScanner/Demo 等占用摄像头的程序。
- 测试脚本用后即删（`_xxx_test.py`），不留在交付目录。
- 改完代码：同步桌面 + MD5 校验 + 语法检查（`ast.parse`）+ 清理 `__pycache__`。