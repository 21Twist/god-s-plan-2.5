# -*- coding: utf-8 -*-
"""FileTool 网页版：BOM 文件拣选 + 一键拍照识别物料编码（二合一）。

启动: python app.py   （自动打开浏览器 http://127.0.0.1:5001）
"""
from __future__ import annotations

import os
import re
import socket
import sys
import threading
import time
import webbrowser
from collections import deque

# ---- CPU 线程配置（必须在导入 torch/paddle 之前设置才生效）----
# 本机为 CPU 版 PaddleOCR：torch(YOLO) 与 paddle 都默认开满 20 个逻辑核，
# 并发/连续跑时严重争用 CPU，使识别从 ~3s 飙到 13~33s（实测）。固定为 8 线程
# 既能充分利用 CPU、又避免超线程争用，实测同进程稳态识别稳定在 ~4s。
# 可通过环境变量 FILETOOL_CPU_THREADS 覆盖。
_FT_THREADS = os.environ.get("FILETOOL_CPU_THREADS", "8")
os.environ.setdefault("OMP_NUM_THREADS", _FT_THREADS)
os.environ.setdefault("MKL_NUM_THREADS", _FT_THREADS)
os.environ.setdefault("OPENBLAS_NUM_THREADS", _FT_THREADS)
os.environ.setdefault("PADDLE_NUM_THREADS", _FT_THREADS)

PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

# CZUR 插件对含中文/非 ASCII 的路径写文件会"静默假成功"（error=0 但文件不落盘），
# 故检测自身路径并提示用户移到纯英文路径
PATH_WARNING = ""
if not all(ord(ch) < 128 for ch in PROJECT_ROOT):
    PATH_WARNING = ("检测到 FileToolWeb 所在路径含中文/特殊字符：CZUR 插件将无法保存照片！"
                    "请把 FileToolWeb 文件夹移到纯英文路径（例如 C:\\FileToolWeb）后重新启动。")

from flask import Flask, jsonify, render_template, request, send_file, abort  # noqa: E402

from services import (  # noqa: E402
    bom_service,
    collect_service,
    config_store,
    file_library,
    supplier_store,
)

DATA_DIR = os.path.join(PROJECT_ROOT, "data")
SCAN_INPUT = os.path.join(DATA_DIR, "scans", "input")
SCAN_RESULT = os.path.join(DATA_DIR, "scans", "result")
UPLOAD_DIR = os.path.join(DATA_DIR, "scans", "upload")
for _d in (SCAN_INPUT, SCAN_RESULT, UPLOAD_DIR):
    os.makedirs(_d, exist_ok=True)

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 64 * 1024 * 1024  # 64MB 上传上限

# 全局 BOM 数据（内存态）
_bom = bom_service.BomService()

# ---------------- 任务状态（单任务） ----------------
_job = {
    "type": None,
    "status": "idle",  # idle / running / done / error
    "lines": [],
    "result": None,
    "lock": threading.Lock(),
}


def _job_append(line: str) -> None:
    with _job["lock"]:
        _job["lines"].append(line)


def _job_start(job_type: str, fn, args: tuple) -> bool:
    with _job["lock"]:
        if _job["status"] == "running":
            return False
        _job["type"] = job_type
        _job["status"] = "running"
        _job["lines"] = []
        _job["result"] = None
    threading.Thread(target=fn, args=args, daemon=True).start()
    return True


def _job_finish(result: dict) -> None:
    with _job["lock"]:
        _job["status"] = "done" if result.get("ok", True) else "error"
        _job["result"] = result


# ---------------- 后台归集（识别先行：编码先显示，归集异步续跑） ----------------
# 与主任务槽位分离：识别一完成主任务立即 done，归集在独立槽位后台执行，
# 用户可立刻进行下一次拍照，不必等资料库扫描/写 Excel 完成。
_collect = {
    "seq": 0,                                   # 递增序号（token）
    "entries": deque(maxlen=8),                 # {token, status, lines, result}
    "lock": threading.Lock(),
}

_COLLECT_MAX_WAIT_LOG = 0.5  # 保留：供前端频率参考


def _start_background_collect(code: str, candidates, supplier, library_folder: str,
                              source_label: str) -> int:
    """启动后台归集线程，返回本次归集的 token（前端用 token 轮询结果）。"""
    with _collect["lock"]:
        _collect["seq"] += 1
        token = _collect["seq"]
        entry = {"token": token, "status": "running", "lines": [], "result": None}
        _collect["entries"].appendleft(entry)

    def runner():
        def log(line: str) -> None:
            # 每条归集只写自己的日志，避免连续拍照时多任务日志串扰
            with _collect["lock"]:
                if entry["status"] == "running":
                    entry["lines"].append(line)

        t0 = time.perf_counter()
        try:
            log(f"=== 后台归集（{source_label}）===")
            result = collect_service.collect_code(_bom, code, supplier,
                                                  library_folder, log=log,
                                                  candidates=candidates)
            dt = time.perf_counter() - t0
            n_skip = len(result.get("skipped_files") or [])
            log(f"归集完成（耗时 {dt:.1f}s）：Excel 新增 {result['excel_added']} 行，"
                f"复制 {len(result['copied'])} 个文件"
                + (f"（跳过已存在 {n_skip} 个）" if n_skip else ""))
            entry["result"] = {**result, "collect_done": True, "collect_took": round(dt, 1)}
            entry["status"] = "done"
        except Exception as e:
            log(f"归集失败: {e}")
            entry["result"] = {"ok": False, "msg": str(e), "collect_done": False}
            entry["status"] = "error"

    threading.Thread(target=runner, daemon=True).start()
    return token


# ---------------- PDF 批量识别（多页图纸，独立槽位） ----------------
# 与主任务槽位 _job 分离：PDF 有几十页、逐页处理，不应阻塞单张"一键拍照"。
# 状态里存逐页结果列表 + 总体进度，前端轮询 /api/pdf/progress 逐页刷新。
PDF_UPLOAD_DIR = os.path.join(DATA_DIR, "scans", "pdf_upload")
PDF_PAGE_DIR = os.path.join(DATA_DIR, "scans", "pdf_pages")
PDF_RESULT_DIR = os.path.join(DATA_DIR, "scans", "pdf_result")
for _d in (PDF_UPLOAD_DIR, PDF_PAGE_DIR, PDF_RESULT_DIR):
    os.makedirs(_d, exist_ok=True)

_pdf_job = {
    "status": "idle",          # idle / running / done / error
    "pdf_name": "",
    "total": 0,                # 总页数
    "current": 0,              # 已处理页数
    "pages": [],               # 每页结果（渲染+识别完整后 append）
    "lines": [],
    "result": None,            # 最终汇总（含总耗时/命中数等）
    "supplier_id": None,
    "library_folder": "",
    "lock": threading.Lock(),
}


def _pdf_append(line: str) -> None:
    with _pdf_job["lock"]:
        _pdf_job["lines"].append(line)


def _run_pdf_recognize(pdf_path: str, supplier_id, library_folder) -> None:
    """PDF 批量识别主逻辑：渲染 → 逐页扫描 → 命中 BOM 的页码后台归集。"""
    import services.pdf_service as ps
    import services.pdf_batch as pb
    from services.bom_service import normalize_code
    engine = (config_store.load_config().get("ocr_engine") or "paddle")

    def log(m):
        _pdf_append(m)

    t0 = time.perf_counter()
    try:
        # 0) 渲染全部页（用时间戳前缀保证唯一，避免并发/重复上传文件名冲突）
        log(f"识别引擎: {'RapidOCR（onnxruntime）' if engine == 'rapid' else ('PaddleOCR（本地）' if engine == 'paddle' else '插件OCR')}")
        run_prefix = f"pdf_{int(time.time() * 1000)}"
        render_dir = PDF_PAGE_DIR
        pages_meta = ps.render_all_pages(pdf_path, render_dir, base=run_prefix,
                                         dpi=300, log=log)
        if not pages_meta:
            raise RuntimeError("PDF 渲染失败（无有效页）")
        page_paths = [r["path"] for r in pages_meta if r["ok"]]
        total = len(page_paths)
        with _pdf_job["lock"]:
            _pdf_job["total"] = total
            _pdf_job["status"] = "running"

        # 1) 逐页识别（on_page 实时刷新进度 + 判断 BOM 命中/启动归集）
        known = {normalize_code(r.code) for r in _bom.rows}
        from services.collect_service import tail_code as _tail_code
        strip_tail = collect_service.tail_strip_enabled()

        def _in_known(c: str) -> bool:
            if normalize_code(c) in known:
                return True
            return bool(strip_tail and normalize_code(_tail_code(c)) in known)

        matched_codes = set()
        page_results = []

        def finish_page(res, idx):
            """每页识别完成后：判断 BOM 命中、启动后台归集、实时写入进度。"""
            nonlocal page_results
            bom_hit = False
            if res.get("scanned"):
                cands = res.get("candidates") or []
                # 显示一致性（v1.4.4）：识别文本或其歧义候选命中 BOM 时，回填
                # BOM 裁决后的编码（与拍照/上传流程 _resolve_ocr_code 一致），
                # 避免 PDF 列表大字/归集汇总显示未纠正的直读文本（如 MH21C→MH2IC）。
                # 去尾模式下若仅末位字母不一致（图纸人工易错），不回填显示——
                # 识别结果照常展示完整编码，归集时以 BOM 编码为准（collect_service）。
                orig = res["code"]
                hit = next((c for c in cands if c != orig and _in_known(c)), None)
                if hit:
                    log(f"编码已按 BOM 自动纠正: {orig} → {hit}")
                    res["code"] = hit
                bom_hit = any(_in_known(c) for c in [res["code"]] + cands)
                if bom_hit and supplier_id and res["code"]:
                    supplier = supplier_store.get_supplier(supplier_id)
                    if supplier and supplier.get("path"):
                        token = _start_background_collect(
                            res["code"], cands, supplier, library_folder,
                            f"PDF 第{res['page']}页")
                        res["collect_token"] = token
                        matched_codes.add(res["code"])
            res["bom_matched"] = bom_hit
            page_results.append(res)
            with _pdf_job["lock"]:
                _pdf_job["pages"] = list(page_results)
                _pdf_job["current"] = idx

        pdf_results = pb.scan_pdf_pages(
            pdf_path, page_paths, PDF_RESULT_DIR,
            ocr_backend=engine, log=log, on_page=finish_page)

        dt = time.perf_counter() - t0
        scanned = sum(1 for r in pdf_results if r.get("scanned"))
        matched = sum(1 for r in pdf_results if r.get("bom_matched"))
        log(f"PDF 识别完成（总耗时 {dt:.1f}s）：{total} 页，"
            f"识别出 {scanned} 页，命中 BOM {matched} 页")
        with _pdf_job["lock"]:
            _pdf_job["status"] = "done"
            _pdf_job["result"] = {
                "ok": True, "total": total, "scanned": scanned,
                "matched": matched, "collect_codes": sorted(matched_codes),
                "took": round(dt, 1),
            }
    except Exception as e:
        log(f"PDF 批量识别失败: {e}")
        with _pdf_job["lock"]:
            _pdf_job["status"] = "error"
            _pdf_job["result"] = {"ok": False, "error": str(e), "total": 0,
                                  "scanned": 0, "matched": 0, "took": 0}


# ---------------- 启动预热 ----------------
# 预热状态（供前端展示："预热中/就绪/失败原因"）
_warmup = {"state": "warming", "yolo": "", "paddle": ""}


def _warmup_backend() -> None:
    """后台预热 YOLO 检测器 + OCR 引擎（模块级单例，按配置 ocr_engine 选 RapidOCR 或 PaddleOCR），
    把 CUDA 初始化 / 模型加载的一次性开销移出用户按键时间轴。"""
    try:
        import services.scanner_service as sc
        sc._get_detector()
        _warmup["yolo"] = "ok"
        print("[warmup] YOLO 检测器预热完成")
    except Exception as e:
        _warmup["yolo"] = f"失败: {e}"
        print(f"[warmup] YOLO 预热失败（不影响使用）: {e}")
    engine = (config_store.load_config().get("ocr_engine") or "paddle")
    try:
        if engine == "rapid":
            from src.rapid_ocr import _get_engine, engine_state, _EXTRA, set_device
            set_device(config_store.load_config().get("ocr_device") or "auto")
        else:
            from src.paddle_ocr import _get_engine, engine_state, _EXTRA
        _get_engine()
        st = engine_state()
        _warmup["paddle"] = st["status"]
        _warmup["backend"] = _EXTRA.get("backend", engine)  # "paddle"/"easyocr"/"rapid"
        _warmup["device"] = _EXTRA.get("device", "")  # rapid: "gpu"/"cpu"（前端展示）
        if _warmup["backend"] == "easyocr":
            print("[warmup] PaddleOCR 加载失败，已自动回退 EasyOCR（本地）")
        else:
            print(f"[warmup] {engine} 引擎预热完成")
    except Exception as e:
        _warmup["paddle"] = f"失败: {e}"
        print(f"[warmup] {engine} 预热失败（不影响使用）: {e}")
    yolo_ok = _warmup.get("yolo") == "ok"
    paddle_ok = _warmup.get("paddle") in ("ready", "", None)
    _warmup["state"] = "ready" if (yolo_ok and paddle_ok) else "warmup_failed"


# ---------------- 任务函数 ----------------
CZUR_PLUGIN_EXE = r"C:\Program Files (x86)\CZUR Plugin Control\CZURPlugin.exe"
CZUR_PLUGIN_PORT = 25014


def _port_open(host: str, port: int, timeout: float = 0.5) -> bool:
    import socket

    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _ensure_czur_plugin(log) -> tuple:
    """确保 CZUR 插件服务可用；不可用时尝试自动启动。返回 (ok, msg)。"""
    import subprocess

    if _port_open("127.0.0.1", CZUR_PLUGIN_PORT):
        return True, ""
    log("CZUR 插件未运行，尝试自动启动...")
    if not os.path.exists(CZUR_PLUGIN_EXE):
        return False, "未找到 CZUR 插件程序，请手动打开『CZUR Scanner』软件"
    try:
        subprocess.Popen([CZUR_PLUGIN_EXE], cwd=os.path.dirname(CZUR_PLUGIN_EXE))
    except OSError as e:
        return False, f"启动 CZUR 插件失败: {e}"
    for _ in range(30):  # 最多等待 15 秒
        time.sleep(0.5)
        if _port_open("127.0.0.1", CZUR_PLUGIN_PORT):
            return True, ""
    return False, ("CZUR 插件未能就绪：请确认扫描仪已连接 USB 并开机，"
                   "或手动打开『CZUR Scanner』软件后重试")


def _run_bom_scan(folder: str, year_filter: str) -> None:
    try:
        files = _bom.scan_excel_files(folder, year_filter, log=_job_append)
        _job_append(f"共找到 {len(files)} 个 Excel 文件，开始解析...")
        _bom.load_files(files, log=_job_append)
        _job_append(f"解析完成：共 {len(_bom.rows)} 条物料编码")
        _job_finish({"ok": True, "file_count": len(files), "row_count": len(_bom.rows)})
    except Exception as e:
        _job_append(f"扫描失败: {e}")
        _job_finish({"ok": False, "error": str(e)})


def _resolve_ocr_code(ocr: dict) -> str:
    """OCR 结果二次裁决：第二段有 1/I、0/O 歧义时，用 BOM 已知编码自动纠正。

    例：OCR 识别出 T.MH21C.01.05.004A（把 I 看成 1），若 BOM 中存在
    T.MH2IC.01.05.004A 而 21C 不存在，则自动采用 MH2IC 版本。
    BOM 中均不存在时返回原样（交前台显示候选，供手动确认）。
    """
    text = (ocr.get("text") or "").strip()
    cands = ocr.get("candidates") or []
    if len(cands) <= 1:
        return text
    from services.bom_service import normalize_code
    known = {normalize_code(r.code) for r in _bom.rows}
    for cand in cands:
        if normalize_code(cand) in known:
            if cand != text:
                _job_append(f"编码已按 BOM 自动纠正: {text} → {cand}")
            return cand
    return text


def _resolve_code_candidates(res: dict) -> tuple:
    """从识别结果取出 (code, code_raw, candidates) 三元组。"""
    code = ""
    code_raw = ""
    candidates = []
    if res.get("code"):
        c_obj = res["code"]
        code = _resolve_ocr_code(c_obj)
        code_raw = c_obj.get("raw") or ""
        candidates = c_obj.get("candidates") or []
    return code, code_raw, candidates


def _bom_matched_candidates(code: str, candidates) -> bool:
    """编码（或任一候选）是否命中已加载的 BOM——命中才自动归集（用户约定）。
    去尾匹配模式开启时，末位"修订字母"忽略（图纸人工易错），命中即自动归集。"""
    from services.bom_service import normalize_code
    from services.collect_service import tail_code, tail_strip_enabled
    known = {normalize_code(r.code) for r in _bom.rows}
    strip = tail_strip_enabled()
    for c in [code] + list(candidates or []):
        if not c:
            continue
        if normalize_code(c) in known:
            return True
        if strip and normalize_code(tail_code(c)) in known:
            return True
    return False


def _finish_recognition(res: dict, supplier_id, library_folder, photo_folder: str) -> None:
    """识别完成后的两阶段处理：
    阶段1：立即返回识别结果（编码/图片/耗时），主任务置为 done，前端立刻展示；
    阶段2：仅当编码命中 BOM（含候选纠正）时，后台异步归集（写 Excel/复制文件）。
    """
    code, code_raw, candidates = _resolve_code_candidates(res)
    supplier = supplier_store.get_supplier(supplier_id) if supplier_id else None
    collect = None
    collecting = False
    collect_token = None
    bom_matched = False
    if res.get("success") and code:
        bom_matched = _bom_matched_candidates(code, candidates)
        if bom_matched and supplier and supplier.get("path"):
            _job_append(f"识别编码: {code}（BOM 已匹配），后台归集中…")
            collect_token = _start_background_collect(
                code, candidates, supplier, library_folder, "拍照识别")
            collecting = True
        elif bom_matched:
            _job_append(f"识别编码: {code}（BOM 已匹配，但未选择供应商，跳过归集）")
        else:
            _job_append(f"识别编码: {code}（BOM 无匹配，未自动归集；可手动输入后归集）")
    elif not res.get("success"):
        _job_append(f"识别未完成: {res.get('error') or '未知错误'}")
    else:
        _job_append("未识别到物料编码（可在页面手动输入后归集）")
    _job_finish({
        "ok": res.get("success"),
        "error": res.get("error"),
        "code": code,
        "code_raw": code_raw,
        "candidates": candidates,
        "bom_matched": bom_matched,
        "collecting": collecting,
        "collect_token": collect_token,
        "times": res.get("times") or {},
        "photo": os.path.basename(res["photo_path"]) if res.get("photo_path") else None,
        "photo_folder": photo_folder,
        "result_photo": os.path.basename(res["result_path"]) if res.get("result_path") else None,
        "collect": None,
    })


def _run_capture(supplier_id, library_folder) -> None:
    ok, msg = _ensure_czur_plugin(_job_append)
    if not ok:
        _job_append(msg)
        _job_finish({"ok": False, "error": msg, "code": "", "photo": None,
                     "result_photo": None, "collect": None})
        return
    import services.scanner_service as sc
    engine = (config_store.load_config().get("ocr_engine") or "paddle")
    try:
        res = sc.capture_scan(SCAN_INPUT, SCAN_RESULT, log=_job_append,
                              ocr_backend=engine)
    except Exception as e:
        _job_append(f"拍照异常: {e}")
        res = {"success": False, "error": str(e), "photo_path": None,
               "result_path": None, "code": None}
    _finish_recognition(res, supplier_id, library_folder, photo_folder="input")


def _run_upload(image_path: str, supplier_id, library_folder) -> None:
    engine = (config_store.load_config().get("ocr_engine") or "paddle")
    # 插件 OCR 需要 CZUR 插件在线；RapidOCR/PaddleOCR 为本地识别，可离线工作
    if engine in ("rapid", "paddle"):
        name = "RapidOCR（onnxruntime）" if engine == "rapid" else "PaddleOCR（本地）"
        _job_append(f"识别引擎: {name}（无需 CZUR 插件）")
    else:
        ok, msg = _ensure_czur_plugin(_job_append)
        if not ok:
            _job_append(msg)
            _job_finish({"ok": False, "error": msg, "code": "", "photo": None,
                         "result_photo": None, "collect": None})
            return
    import services.scanner_service as sc
    try:
        res = sc.recognize_image_file(image_path, SCAN_RESULT, log=_job_append,
                                      ocr_backend=engine)
    except Exception as e:
        _job_append(f"识别异常: {e}")
        res = {"success": False, "error": str(e), "photo_path": image_path,
               "result_path": None, "code": None}
    _finish_recognition(res, supplier_id, library_folder, photo_folder="upload")


def _run_bom_collect(supplier_id, library_folder, codes) -> None:
    supplier = supplier_store.get_supplier(supplier_id) if supplier_id else None
    try:
        total = collect_service.collect_many(_bom, codes, supplier,
                                             library_folder, log=_job_append)
        _job_append(f"批量归集完成：Excel 新增 {total['excel_added']} 行，"
                    f"复制 {len(total['copied'])} 个文件")
        _job_finish({"ok": True, **total})
    except Exception as e:
        _job_append(f"批量归集失败: {e}")
        _job_finish({"ok": False, "error": str(e)})


# ---------------- 页面 ----------------
@app.route("/")
def index():
    return render_template("index.html")


# ---------------- 配置 / 供应商 ----------------
@app.route("/api/config", methods=["GET", "POST"])
def api_config():
    if request.method == "POST":
        cfg = config_store.save_config(request.json or {})
        # v1.4.5：rapid 引擎切换计算设备后立即生效（重建引擎单例，后台加载）
        if cfg.get("ocr_engine") == "rapid":
            try:
                from src.rapid_ocr import set_device, reset_engine, _get_engine, _EXTRA
                set_device(cfg.get("ocr_device") or "auto")
                reset_engine()
                _warmup["paddle"] = "reloading"
                _warmup["state"] = "warming"

                def _rebuild():
                    _get_engine()
                    _warmup["paddle"] = "ready"
                    _warmup["device"] = _EXTRA.get("device", "")
                    _warmup["state"] = "ready"

                threading.Thread(target=_rebuild, daemon=True).start()
            except Exception:
                pass
        return jsonify(cfg)
    cfg = config_store.load_config()
    cfg["path_warning"] = PATH_WARNING
    cfg["warmup"] = dict(_warmup)  # 引擎预热状态（前端展示）
    return jsonify(cfg)


@app.route("/api/suppliers", methods=["GET", "POST"])
def api_suppliers():
    if request.method == "POST":
        body = request.json or {}
        name = body.get("name", "").strip()
        path = body.get("path", "").strip()
        if not name:
            return jsonify({"ok": False, "msg": "供应商名称不能为空"}), 400
        if not path:
            return jsonify({"ok": False, "msg": "供应商路径不能为空"}), 400
        return jsonify({"ok": True, "supplier": supplier_store.add_supplier(name, path)})
    return jsonify({"ok": True, "suppliers": supplier_store.list_suppliers()})


@app.route("/api/suppliers/<sid>", methods=["PUT", "DELETE"])
def api_supplier_item(sid):
    if request.method == "PUT":
        body = request.json or {}
        s = supplier_store.update_supplier(
            sid, body.get("name", ""), body.get("path", ""))
        if not s:
            return jsonify({"ok": False, "msg": "供应商不存在"}), 404
        return jsonify({"ok": True, "supplier": s})
    if supplier_store.delete_supplier(sid):
        return jsonify({"ok": True})
    return jsonify({"ok": False, "msg": "供应商不存在"}), 404


# ---------------- BOM ----------------
@app.route("/api/bom/stats")
def api_bom_stats():
    tpl = _bom.template
    return jsonify({
        "row_count": len(_bom.rows),
        "template": {
            "source_path": tpl.source_path,
            "sheet_name": tpl.sheet_name,
            "header_row": tpl.header_row,
            "material_col": tpl.material_col,
            "max_col": tpl.max_col,
        } if tpl else None,
    })


@app.route("/api/bom/rows")
def api_bom_rows():
    q = (request.args.get("q") or "").strip()
    limit = min(int(request.args.get("limit", 5000)), 20000)
    rows = _bom.rows
    if q:
        up = q.upper()
        rows = [r for r in rows if up in r.code.upper()]
    return jsonify({
        "total": len(_bom.rows),
        "filtered": len(rows),
        "rows": [
            {"code": r.code, "source": os.path.basename(r.source_path)}
            for r in rows[:limit]
        ],
    })


# ---------------- 任务 ----------------
@app.route("/api/job/start", methods=["POST"])
def api_job_start():
    body = request.json or {}
    cfg = config_store.load_config()
    jt = body.get("type")

    if jt == "bom_scan":
        folder = (body.get("folder") or cfg.get("bom_folder") or "").strip()
        year = (body.get("year_filter") or cfg.get("year_filter") or "全部").strip()
        if not folder:
            return jsonify({"ok": False, "msg": "请先填写 BOM 文件夹路径"})
        if not os.path.isdir(folder):
            return jsonify({"ok": False, "msg": f"文件夹不存在: {folder}"})
        cfg = config_store.save_config({"bom_folder": folder, "year_filter": year})
        ok = _job_start("bom_scan", _run_bom_scan, (folder, year))
        return jsonify({"ok": ok, "msg": "任务已启动" if ok else "已有任务在运行"})

    if jt == "capture":
        supplier_id = body.get("supplier_id")
        library = (body.get("library_folder") or cfg.get("library_folder") or "").strip()
        ok = _job_start("capture", _run_capture, (supplier_id, library))
        return jsonify({"ok": ok, "msg": "拍照任务已启动" if ok else "已有任务在运行"})

    if jt == "upload":
        filename = body.get("filename", "")
        supplier_id = body.get("supplier_id")
        library = (body.get("library_folder") or cfg.get("library_folder") or "").strip()
        image_path = os.path.join(UPLOAD_DIR, os.path.basename(filename))
        if not filename or not os.path.exists(image_path):
            return jsonify({"ok": False, "msg": "上传文件不存在"})
        ok = _job_start("upload", _run_upload, (image_path, supplier_id, library))
        return jsonify({"ok": ok, "msg": "识别任务已启动" if ok else "已有任务在运行"})

    if jt == "bom_collect":
        codes = [c for c in (body.get("codes") or []) if str(c).strip()]
        if not codes:
            return jsonify({"ok": False, "msg": "未选择物料编码"})
        supplier_id = body.get("supplier_id")
        library = (body.get("library_folder") or cfg.get("library_folder") or "").strip()
        if not supplier_id:
            return jsonify({"ok": False, "msg": "请先选择供应商"})
        ok = _job_start("bom_collect", _run_bom_collect,
                        (supplier_id, library, codes))
        return jsonify({"ok": ok, "msg": "批量归集已启动" if ok else "已有任务在运行"})

    return jsonify({"ok": False, "msg": f"未知任务类型: {jt}"}), 400


@app.route("/api/job")
def api_job():
    since = int(request.args.get("since", 0))
    with _job["lock"]:
        lines = _job["lines"][since:]
        status = _job["status"]
        result = _job["result"]
        jt = _job["type"]
    return jsonify({
        "type": jt,
        "status": status,
        "since": since + len(lines),
        "lines": lines,
        "result": result,
    })


@app.route("/api/job/collect")
def api_job_collect():
    """后台归集进度查询：前端用识别结果里的 collect_token 轮询。"""
    since = int(request.args.get("since", 0))
    token = int(request.args.get("token", 0) or 0)
    with _collect["lock"]:
        entry = next((e for e in _collect["entries"] if e["token"] == token), None)
        if entry is None:
            return jsonify({"token": token, "status": "gone", "since": since,
                            "lines": [], "result": None})
        lines = entry["lines"][since:]
        return jsonify({
            "token": token,
            "status": entry["status"],
            "since": since + len(lines),
            "lines": lines,
            "result": entry["result"],
        })


# ---------------- 手动归集 / 资料库搜索 ----------------
@app.route("/api/collect", methods=["POST"])
def api_collect():
    body = request.json or {}
    code = (body.get("code") or "").strip()
    supplier_id = body.get("supplier_id")
    library = (body.get("library_folder") or
               config_store.load_config().get("library_folder") or "").strip()
    if not code:
        return jsonify({"ok": False, "msg": "请输入物料编码"}), 400
    if not supplier_id:
        return jsonify({"ok": False, "msg": "请先选择供应商"}), 400
    supplier = supplier_store.get_supplier(supplier_id)
    if not supplier:
        return jsonify({"ok": False, "msg": "供应商不存在"}), 404
    result = collect_service.collect_code(_bom, code, supplier, library)
    result["ok"] = True
    return jsonify(result)


@app.route("/api/recollect", methods=["POST"])
def api_recollect():
    """PDF 未匹配页人工改码后补归集（v1.4.8 复核清单）。
    识别错了/匹配不上的页，人工把编码改对后一键查 BOM 并归集（写 Excel/复制文件）。"""
    body = request.json or {}
    code = (body.get("code") or "").strip()
    supplier_id = body.get("supplier_id")
    library = (body.get("library_folder") or
               config_store.load_config().get("library_folder") or "").strip()
    if not code:
        return jsonify({"ok": False, "msg": "请输入改正后的物料编码"}), 400
    if not supplier_id:
        return jsonify({"ok": False, "msg": "请先选择供应商"}), 400
    supplier = supplier_store.get_supplier(supplier_id)
    if not supplier:
        return jsonify({"ok": False, "msg": "供应商不存在"}), 404
    result = collect_service.collect_code(_bom, code, supplier, library)
    result["ok"] = True
    return jsonify(result)


@app.route("/api/library/search")
def api_library_search():
    code = (request.args.get("code") or "").strip()
    library = (request.args.get("library_folder") or
               config_store.load_config().get("library_folder") or "").strip()
    if not code or not library or not os.path.isdir(library):
        return jsonify({"ok": False, "msg": "请先设置资料库文件夹并输入编码",
                        "hits": []})
    hits = file_library.search_files(library, code)
    matched_code = code
    # 去尾匹配模式：全码无命中时，按忽略末位字母再查（图纸末位人工易错）
    if not hits:
        from services.collect_service import tail_code, tail_strip_enabled
        if tail_strip_enabled():
            t = tail_code(code)
            if t and t != code:
                hits_t = file_library.search_files(library, t)
                if hits_t:
                    hits = hits_t
                    matched_code = t
    return jsonify({"ok": True, "code": matched_code,
                    "hits": [{"name": h.name, "size": h.size} for h in hits]})


# ---------------- 上传图片识别 ----------------
@app.route("/api/recognize-upload", methods=["POST"])
def api_recognize_upload():
    f = request.files.get("file")
    if not f or not f.filename:
        return jsonify({"ok": False, "msg": "未收到文件"}), 400
    ext = os.path.splitext(f.filename)[1].lower()
    if ext not in (".jpg", ".jpeg", ".png", ".bmp", ".webp"):
        return jsonify({"ok": False, "msg": f"不支持的图片格式: {ext}"}), 400
    name = f"upload_{int(time.time() * 1000)}{ext}"
    path = os.path.join(UPLOAD_DIR, name)
    f.save(path)
    return jsonify({"ok": True, "filename": name})


# ---------------- PDF 批量识别 API ----------------
@app.route("/api/recognize-pdf", methods=["POST"])
def api_recognize_pdf():
    """上传 PDF 并启动批量识别（返回 pdf_token / total 页数预读）。"""
    with _pdf_job["lock"]:
        if _pdf_job["status"] == "running":
            return jsonify({"ok": False, "msg": "已有 PDF 正在识别，请先等待完成"}), 409
    f = request.files.get("file")
    if not f or not f.filename:
        return jsonify({"ok": False, "msg": "未收到文件"}), 400
    ext = os.path.splitext(f.filename)[1].lower()
    if ext != ".pdf":
        return jsonify({"ok": False, "msg": f"不支持的格式（仅 PDF）: {ext}"}), 400
    supplier_id = request.form.get("supplier_id", "")
    library_folder = request.form.get("library_folder", "")
    name = f"pdf_{int(time.time() * 1000)}.pdf"
    path = os.path.join(PDF_UPLOAD_DIR, name)
    f.save(path)
    # 预读页数（读 PDF 元数据，不渲染）
    try:
        import services.pdf_service as ps
        n = ps.page_count(path)
    except Exception as e:
        n = 0
    with _pdf_job["lock"]:
        _pdf_job.update({
            "status": "running", "pdf_name": f.filename, "total": n,
            "current": 0, "pages": [], "lines": [], "result": None,
            "supplier_id": supplier_id, "library_folder": library_folder,
        })
    threading.Thread(target=_run_pdf_recognize,
                     args=(path, supplier_id, library_folder),
                     daemon=True).start()
    return jsonify({"ok": True, "pdf_token": int(time.time() * 1000),
                    "total_pages": n})


@app.route("/api/pdf/progress")
def api_pdf_progress():
    """返回 PDF 批量识别进度（前端轮询，逐页刷新）。"""
    with _pdf_job["lock"]:
        return jsonify({
            "status": _pdf_job["status"],
            "pdf_name": _pdf_job["pdf_name"],
            "total": _pdf_job["total"],
            "current": _pdf_job["current"],
            "pages": _pdf_job["pages"],
            "lines": list(_pdf_job["lines"])[-60:],
            "result": _pdf_job["result"],
        })


# ---------------- 图片访问 ----------------
_IMAGE_DIRS = {"input": SCAN_INPUT, "result": SCAN_RESULT, "upload": UPLOAD_DIR,
               "pdf_pages": PDF_PAGE_DIR, "pdf_result": PDF_RESULT_DIR}


@app.route("/scans/<folder>/<name>")
def scans(folder, name):
    base = _IMAGE_DIRS.get(folder)
    if base is None or not re.fullmatch(r"[\w.\-]+", name or ""):
        abort(404)
    p = os.path.join(base, name)
    if not os.path.exists(p):
        abort(404)
    return send_file(p, mimetype="image/jpeg")


if __name__ == "__main__":
    # 自动挑选可用端口（5001 起），避免与其他服务冲突
    port = 5001
    for candidate in range(5001, 5051):
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", candidate))
                port = candidate
                break
            except OSError:
                continue
    url = f"http://127.0.0.1:{port}"
    threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    # 后台预热 YOLO + PaddleOCR：把首次拍照的 CUDA/模型加载移出用户按键时间轴
    threading.Thread(target=_warmup_backend, daemon=True).start()
    print(f"FileTool 网页版: {url}")
    app.run(host="127.0.0.1", port=port, debug=False, threaded=True)
