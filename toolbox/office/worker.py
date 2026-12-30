"""商衡 SI 匿名工具箱专用 Office 转换服务（TB2-02）。

在断网（network_mode: none）、只读根、非 root 的独立容器中运行，仅使用 Python 标准库与
容器内 LibreOffice（Writer / Calc / Impress）。与主站 converter 完全隔离：
- 仅消费共享内存盘子区 /spool/office/{in,work,ready} 的 Manifest v2 任务；
- 心跳文件 /spool/office/office-worker.alive（支持 --check 健康检查）；
- 沿用无界面调用、独立临时 UserInstallation、禁宏与禁外链配置、超时杀进程组与原子交接；
- 不支持音频或任意自定义过滤器，只接受白名单操作码：
  word_pdf / excel_pdf / slides_pdf / doc_docx / xls_xlsx / office_batch。

日志仅记录操作码、件数、用量、耗时与状态码，绝不记录文件名、正文或敏感信息。
"""
from __future__ import annotations

import importlib.util
import io
import json
import os
import re
import resource
import shutil
import signal
import stat
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any


def _load_shared_core():
    """加载与主站同源的纯标准库 office_check_core（优先同目录，测试回退仓库路径）。"""
    local_core = Path(__file__).resolve().parent / "office_check_core.py"
    repo_core = Path(__file__).resolve().parents[2] / "backend" / "app" / "tasks" / "office_check_core.py"
    target = local_core if local_core.is_file() else repo_core
    if not target.is_file():
        raise RuntimeError("Missing shared office_check_core.py")
    spec = importlib.util.spec_from_file_location("_office_worker_check_core", target)
    if spec is None or spec.loader is None:
        raise RuntimeError("Failed to load office_check_core.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_check_core = _load_shared_core()

SPOOL_ROOT = Path(os.environ.get("TOOLBOX_SPOOL_DIR", "/spool"))
OFFICE_ZONE = Path(os.environ.get("TOOLBOX_OFFICE_SPOOL_DIR", str(SPOOL_ROOT / "office")))
SOFFICE = ["soffice"]

POLL_SECONDS = 0.25
DEFAULT_TIMEOUT_SECONDS = 180
DEFAULT_MAX_OUTPUT_BYTES = 100 * 1024 * 1024
OFFICE_ZONE_BYTES = 256 * 1024 * 1024
CONTROL_RESERVE = 64 * 1024  # 同 API，保留取消信号和清理回执的空间
DEFAULT_MAX_BATCH_PAGES = 200
ALIVE_FILENAME = "office-worker.alive"
PIPE_LINK = ".lo-tmp"
ALIVE_MAX_AGE = 30.0
STALE_SECONDS = 300

MIME_PDF = "application/pdf"
MIME_ZIP = "application/zip"
MIME_DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
MIME_XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

ALLOWED_OPERATIONS = frozenset({
    "word_pdf",
    "excel_pdf",
    "slides_pdf",
    "doc_docx",
    "xls_xlsx",
    "office_batch",
})

_WORD_EXTS = frozenset({".doc", ".docx"})
_EXCEL_EXTS = frozenset({".xls", ".xlsx"})
_SLIDES_EXTS = frozenset({".ppt", ".pptx"})
_OFFICE_EXTS = _WORD_EXTS | _EXCEL_EXTS | _SLIDES_EXTS

_JOB_ID_RE = re.compile(r"\A[0-9a-f]{32}\Z")
_PAGE_RANGE_RE = re.compile(r"\A\d+(?:\s*-\s*\d+)?(?:\s*,\s*\d+(?:\s*-\s*\d+)?)*\Z")
_PDF_PAGE_RE = re.compile(rb"/Type\s*/Page(?!s)\b")

# 禁用宏执行与外部链接自动更新的 LibreOffice 用户配置（配合断网容器双保险）
_HARDENED_LO_XCU = """<?xml version="1.0" encoding="UTF-8"?>
<oor:items xmlns:oor="http://openoffice.org/2001/registry" xmlns:xs="http://www.w3.org/2001/XMLSchema" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
  <item oor:path="/org.openoffice.Office.Common/Security/Scripting">
    <prop oor:name="MacroSecurityLevel" oor:op="fuse"><value>3</value></prop>
    <prop oor:name="DisableMacrosExecution" oor:op="fuse"><value>true</value></prop>
  </item>
  <item oor:path="/org.openoffice.Office.Calc/Content/Update">
    <prop oor:name="Link" oor:op="fuse"><value>2</value></prop>
  </item>
  <item oor:path="/org.openoffice.Office.Writer/Content/Update">
    <prop oor:name="Link" oor:op="fuse"><value>2</value></prop>
  </item>
</oor:items>
"""

_stop = False


def log(msg: str) -> None:
    print(f"{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())} toolbox-office {msg}", flush=True)


def ensure_dirs(zone: Path) -> None:
    zone.mkdir(parents=True, exist_ok=True)
    for name in ("in", "work", "ready"):
        d = zone / name
        d.mkdir(exist_ok=True)
        try:
            if stat.S_IMODE(d.stat().st_mode) != 0o2770:
                d.chmod(0o2770)
        except OSError:
            pass


def heartbeat(zone: Path) -> None:
    alive = zone / ALIVE_FILENAME
    try:
        alive.touch(mode=0o660)
        os.utime(alive, None)
    except OSError:
        alive.touch()


def check_health(zone: Path) -> int:
    try:
        age = time.time() - (zone / ALIVE_FILENAME).stat().st_mtime
    except OSError:
        return 1
    return 0 if age <= ALIVE_MAX_AGE else 1


def _remove(path: Path) -> None:
    try:
        if path.is_symlink() or path.is_file():
            path.unlink(missing_ok=True)
        elif path.exists():
            shutil.rmtree(path, ignore_errors=True)
    except FileNotFoundError:
        pass


def _is_cancelled(zone: Path, job_id: str) -> bool:
    return (zone / "in" / f"{job_id}.cancel").exists()


def _kill_group(proc: subprocess.Popen) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, AttributeError):
        try:
            proc.kill()
        except OSError:
            pass


def _reap() -> None:
    if not hasattr(os, "waitpid"):
        return
    while True:
        try:
            pid, _ = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            return
        if pid == 0:
            return


def _prepare_profile(profile: Path) -> None:
    user_dir = profile / "user"
    user_dir.mkdir(parents=True, exist_ok=True)
    (user_dir / "registrymodifications.xcu").write_text(_HARDENED_LO_XCU, encoding="utf-8")


class _LimitReached(Exception):
    pass


class _Budget:
    """单次领取共用的截止点和字节余量。只量 work 一次，包含 input 和逐件配置。"""

    def __init__(self, work: Path, started: float, limits: dict[str, Any]):
        self.work = work
        self.cancel = work.parent.parent / "in" / f"{work.name}.cancel"
        self.deadline = min(
            started + DEFAULT_TIMEOUT_SECONDS,
            started + float(limits.get("remaining_seconds", DEFAULT_TIMEOUT_SECONDS)),
            float(limits.get("deadline_monotonic", float("inf"))),
        )
        self.temp = min(OFFICE_ZONE_BYTES, int(limits.get("max_temp_bytes", OFFICE_ZONE_BYTES)))
        self.output = min(DEFAULT_MAX_OUTPUT_BYTES, int(limits.get("max_output_bytes", DEFAULT_MAX_OUTPUT_BYTES)))
        self.index = 0
        self.peak = 0

    def remaining(self) -> float:
        if self.cancel.exists():
            raise _LimitReached("cancelled_by_user")
        seconds = self.deadline - time.monotonic()
        if _stop or seconds <= 0:
            raise _LimitReached("process_timeout")
        return seconds

    def space(self, extra: int = 0) -> int:
        self.remaining()
        used = _dir_bytes(self.work)
        self.peak = max(self.peak, used)
        free = min(self.temp - used, shutil.disk_usage(self.work).free - CONTROL_RESERVE)
        if extra > free:
            raise _LimitReached("spool_full")
        return free


class _ZipTarget(io.FileIO):
    """串行写入时其他文件大小固定，按写入后的文件长度限额，回填 ZIP 头不重复扣款。"""

    def __init__(self, path: Path, budget: _Budget, *, final: bool):
        self.budget = budget
        self.free = budget.space()
        self.final = final
        self.unpacked = 0
        super().__init__(path, "xb")

    def write(self, data: bytes) -> int:
        self.budget.remaining()
        end = self.tell() + len(data)
        if self.final and end > self.budget.output:
            raise _LimitReached("output_size_exceeded")
        if end + self.unpacked > self.free:
            raise _LimitReached("spool_full")
        return super().write(data)


def _apply_xlsx_fit_to_page_width(src_xlsx: Path, dst_xlsx: Path, budget: _Budget | None = None) -> None:
    """将工作簿内每张工作表的打印设置调整为“每表一页宽、高度自动分页”，不强塞成一页高。"""
    ns_main = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    ET.register_namespace("", ns_main)
    ET.register_namespace("r", "http://schemas.openxmlformats.org/officeDocument/2006/relationships")
    ET.register_namespace("mc", "http://schemas.openxmlformats.org/markup-compatibility/2006")
    ET.register_namespace("x14ac", "http://schemas.microsoft.com/office/spreadsheetml/2009/9/ac")

    with (
        zipfile.ZipFile(src_xlsx, "r") as zin,
        _ZipTarget(dst_xlsx, budget, final=False) if budget else dst_xlsx.open("wb") as target,
        zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as zout,
    ):
        for info in zin.infolist():
            if budget:
                budget.space(info.file_size)
            raw = zin.read(info.filename)
            if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", info.filename):
                try:
                    root = ET.fromstring(raw)
                    tag_sheet_pr = f"{{{ns_main}}}sheetPr"
                    tag_page_setup_pr = f"{{{ns_main}}}pageSetUpPr"
                    tag_page_setup = f"{{{ns_main}}}pageSetup"

                    sheet_pr = root.find(tag_sheet_pr)
                    if sheet_pr is None:
                        sheet_pr = ET.Element(tag_sheet_pr)
                        root.insert(0, sheet_pr)
                    psu_pr = sheet_pr.find(tag_page_setup_pr)
                    if psu_pr is None:
                        psu_pr = ET.SubElement(sheet_pr, tag_page_setup_pr)
                    psu_pr.set("fitToPage", "1")

                    page_setup = root.find(tag_page_setup)
                    if page_setup is None:
                        page_setup = ET.SubElement(root, tag_page_setup)
                    page_setup.set("fitToWidth", "1")
                    page_setup.set("fitToHeight", "0")
                    raw = ET.tostring(root, encoding="utf-8", xml_declaration=True)
                except ET.ParseError:
                    pass
            if budget:
                target.unpacked = len(raw)
                budget.space(len(raw))
            zout.writestr(info, raw)
            del raw
            if budget:
                target.unpacked = 0


def build_convert_filter(ext: str, target: str, params: dict[str, Any]) -> str:
    """根据白名单扩展名与参数构造安全的 LibreOffice --convert-to 过滤器字符串。"""
    ext_l = ext.lower()
    if target == "docx":
        return "docx:MS Word 2007 XML"
    if target == "xlsx":
        return "xlsx:Calc MS Excel 2007 XML"

    # 目标为 PDF
    page_spec = str(params.get("page_numbers", "all")).strip()
    filter_data: dict[str, dict[str, Any]] = {}
    if page_spec and page_spec.lower() != "all":
        if not _PAGE_RANGE_RE.match(page_spec):
            raise ValueError("invalid_page_range")
        filter_data["PageRange"] = {"type": "string", "value": page_spec.replace(" ", "")}

    if ext_l in _WORD_EXTS:
        flt = "writer_pdf_Export"
    elif ext_l in _EXCEL_EXTS:
        flt = "calc_pdf_Export"
    elif ext_l in _SLIDES_EXTS:
        flt = "impress_pdf_Export"
        filter_data["ExportNotesPages"] = {"type": "boolean", "value": "false"}
        filter_data["ExportHiddenSlides"] = {"type": "boolean", "value": "false"}
    else:
        raise ValueError("unsupported_extension")

    if filter_data:
        return f"pdf:{flt}:{json.dumps(filter_data, separators=(',', ':'))}"
    return f"pdf:{flt}"


def run_soffice(
    src: Path,
    outdir: Path,
    convert_filter: str,
    profile: Path,
    deadline_mono: float,
    zone: Path,
    job_id: str,
    *,
    budget: _Budget | None = None,
    output_left: int | None = None,
) -> tuple[str, int | None]:
    """执行一次 LibreOffice 转换，返回 ('OK'|'TIMEOUT'|'CANCELLED'|'FAILED', returncode)。"""
    if budget:
        budget.space(len(_HARDENED_LO_XCU.encode()))
        if output_left is not None and output_left <= 0:
            raise _LimitReached("output_size_exceeded")
    _prepare_profile(profile)
    outdir.mkdir(parents=True, exist_ok=True)
    output = outdir / f"{src.stem}.{convert_filter.split(':', 1)[0]}"
    cmd = list(SOFFICE) + [
        f"-env:UserInstallation={profile.as_uri()}",
        "--headless",
        "--norestore",
        "--nolockcheck",
        "--nodefault",
        "--convert-to",
        convert_filter,
        "--outdir",
        str(outdir),
        str(src),
    ]
    kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "env": {
            **os.environ, "HOME": str(profile), "TMPDIR": str(profile),
            "TMP": str(profile), "TEMP": str(profile),
            "XDG_CACHE_HOME": str(profile / "cache"),
            "XDG_CONFIG_HOME": str(profile / "config"),
            "XDG_DATA_HOME": str(profile / "data"),
        },
    }
    if os.name == "posix":
        kwargs["start_new_session"] = True
    if budget:
        # 子进程还要写配置，单文件硬上限取临时余量，成品另查剩余输出。
        free = budget.space(1)
        kwargs["preexec_fn"] = lambda: resource.setrlimit(resource.RLIMIT_FSIZE, (free, free))

    proc = subprocess.Popen(cmd, **kwargs)
    status = "OK"
    try:
        while True:
            if budget:
                budget.space(1)
                if output_left is not None and output.is_file() and output.stat().st_size > output_left:
                    raise _LimitReached("output_size_exceeded")
            remaining = deadline_mono - time.monotonic()
            if _stop or remaining <= 0:
                status = "TIMEOUT"
                _kill_group(proc)
                proc.wait()
                break
            if _is_cancelled(zone, job_id):
                status = "CANCELLED"
                _kill_group(proc)
                proc.wait()
                break
            try:
                proc.wait(timeout=min(0.05, remaining))
                break
            except subprocess.TimeoutExpired:
                heartbeat(zone)
    finally:
        _kill_group(proc)
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        _reap()

    if budget:
        budget.space(1 if proc.returncode else 0)
        if proc.returncode == -signal.SIGXFSZ:
            raise _LimitReached("spool_full")
        if output_left is not None and output.is_file() and output.stat().st_size > output_left:
            raise _LimitReached("output_size_exceeded")
    if status != "OK":
        return status, None
    return ("OK" if proc.returncode == 0 else "FAILED"), proc.returncode


def _verify_pdf_file(path: Path, max_bytes: int) -> tuple[bool, str, int]:
    """复检 PDF 输出：存在、常规文件、未超限、%PDF- 魔数、含页面对象。"""
    try:
        st = path.lstat()
    except FileNotFoundError:
        return False, "no_output", 0
    if not stat.S_ISREG(st.st_mode) or st.st_size <= 0:
        return False, "corrupted_output", 0
    if st.st_size > max_bytes:
        return False, "output_size_exceeded", 0
    data = path.read_bytes()
    if not data[:1024].lstrip().startswith(b"%PDF-"):
        return False, "corrupted_output", 0
    pages = len(_PDF_PAGE_RE.findall(data))
    if pages <= 0:
        return False, "corrupted_output", 0
    return True, "", pages


def _verify_ooxml_file(path: Path, expected_ext: str, max_bytes: int) -> tuple[bool, str]:
    """复检 DOCX/XLSX 输出：直接复用同源 office_check_core，校验结构、主部件 XML 与无宏。"""
    try:
        st = path.lstat()
    except FileNotFoundError:
        return False, "no_output"
    if not stat.S_ISREG(st.st_mode) or st.st_size <= 0:
        return False, "corrupted_output"
    if st.st_size > max_bytes:
        return False, "output_size_exceeded"
    try:
        with path.open("rb") as fh:
            _check_core.check_ooxml_core(
                fh,
                expected_ext,
                path.name,
                allow_presentation=False,
                verify_main_xml=True,
            )
    except _check_core.FileCheckError as exc:
        if exc.code == "MACRO_NOT_ALLOWED":
            return False, "macro_not_allowed"
        return False, "corrupted_output"
    except Exception:
        return False, "corrupted_output"
    return True, ""


def _dir_bytes(base: Path) -> int:
    if not base.exists():
        return 0
    total = 0
    for walk_root, _, files in os.walk(base):
        for name in files:
            try:
                total += os.lstat(os.path.join(walk_root, name)).st_size
            except FileNotFoundError:
                pass
    return total


def _publish_cancelled(zone: Path, job_id: str) -> None:
    """按 01-R1 取消确认契约：原子写出 ready/{job_id}.cancelled，绝不写入 result.json。"""
    ready_dir = zone / "ready"
    ready_dir.mkdir(parents=True, exist_ok=True)
    _remove(ready_dir / f"{job_id}.tmp")
    _remove(ready_dir / job_id)
    tmp_ack = ready_dir / f"{job_id}.cancelled.tmp"
    final_ack = ready_dir / f"{job_id}.cancelled"
    tmp_ack.write_text("cancelled", encoding="utf-8")
    os.replace(tmp_ack, final_ack)


def _publish_result(
    zone: Path, job_id: str, payload: dict[str, Any],
    output_file: Path | None = None, *, budget: _Budget | None = None,
) -> None:
    tmp_ready = zone / "ready" / f"{job_id}.tmp"
    final_ready = zone / "ready" / job_id
    _remove(tmp_ready)
    tmp_ready.mkdir(parents=True, exist_ok=True)
    receipt = json.dumps(payload, ensure_ascii=False).encode()
    if budget:
        budget.space(len(receipt))
    if output_file is not None and payload.get("ok"):
        out_name = str(payload["output_filename"])
        os.replace(output_file, tmp_ready / out_name)
    (tmp_ready / "result.json").write_bytes(receipt)
    _remove(final_ready)
    if budget:
        budget.remaining()
    tmp_ready.rename(final_ready)


def _fail_payload(
    code: str,
    message: str,
    *,
    file_index: int | None = None,
    page_number: int | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "schema_version": 2,
        "ok": False,
        "error_code": code,
        "error_message": message,
    }
    if file_index is not None:
        payload["file_index"] = file_index
    if page_number is not None:
        payload["page_number"] = page_number
    return payload


def _convert_single_to_pdf(
    *,
    src: Path,
    ext: str,
    params: dict[str, Any],
    work_dir: Path,
    budget: _Budget,
    max_output_bytes: int,
    zone: Path,
    job_id: str,
    file_index: int,
) -> tuple[Path | None, int, dict[str, Any] | None]:
    """将单件 Office 文档转换为 PDF，返回 (pdf_path, pages, fail_payload_or_None)。"""
    effective_src = src
    effective_ext = ext.lower()
    fit_width = bool(params.get("fit_to_page_width", False)) and effective_ext in _EXCEL_EXTS

    if fit_width:
        # 旧 .xls 先升为临时 .xlsx 再设置每表一页宽，确保高度自动分页不挤压
        if effective_ext == ".xls":
            up_dir = work_dir / f"up_{file_index:02d}"
            up_profile = work_dir / f"up_profile_{file_index:02d}"
            st, _ = run_soffice(
                effective_src,
                up_dir,
                "xlsx:Calc MS Excel 2007 XML",
                up_profile,
                budget.deadline,
                zone,
                job_id,
                budget=budget,
            )
            _remove(up_profile)
            if st == "CANCELLED":
                return None, 0, _fail_payload("cancelled_by_user", "任务已取消。", file_index=file_index)
            if st == "TIMEOUT":
                return None, 0, _fail_payload("process_timeout", f"第 {file_index + 1} 个文件转换超时。", file_index=file_index)
            upgraded = up_dir / f"{effective_src.stem}.xlsx"
            ok_up, _ = _verify_ooxml_file(upgraded, "xlsx", budget.temp)
            if st != "OK" or not ok_up:
                return None, 0, _fail_payload(
                    "office_convert_failed",
                    f"第 {file_index + 1} 个表格转换失败，请检查文件是否损坏或带打开密码。",
                    file_index=file_index,
                )
            effective_src = upgraded
            effective_ext = ".xlsx"

        patched = work_dir / f"fit_{file_index:02d}.xlsx"
        _apply_xlsx_fit_to_page_width(effective_src, patched, budget)
        if ext.lower() == ".xls":
            _remove(up_dir)
        effective_src = patched

    try:
        flt = build_convert_filter(effective_ext, "pdf", params)
    except ValueError:
        return None, 0, _fail_payload("invalid_params", "转换参数或文件类型不受支持。", file_index=file_index)

    outdir = work_dir / f"pdf_{file_index:02d}"
    profile = work_dir / f"profile_{file_index:02d}"
    st, _ = run_soffice(
        effective_src, outdir, flt, profile, budget.deadline, zone, job_id,
        budget=budget, output_left=max_output_bytes,
    )
    _remove(profile)
    if fit_width:
        _remove(patched)

    if st == "CANCELLED":
        return None, 0, _fail_payload("cancelled_by_user", "任务已取消。", file_index=file_index)
    if st == "TIMEOUT":
        return None, 0, _fail_payload("process_timeout", f"第 {file_index + 1} 个文件转换超时。", file_index=file_index)
    if st != "OK":
        return None, 0, _fail_payload(
            "office_convert_failed",
            f"第 {file_index + 1} 个文件转换失败，请确认未设打开密码且内容完整。",
            file_index=file_index,
        )

    out_pdf = outdir / f"{effective_src.stem}.pdf"
    ok_pdf, err_code, pages = _verify_pdf_file(out_pdf, max_output_bytes)
    if not ok_pdf:
        if err_code == "output_size_exceeded":
            return None, 0, _fail_payload("output_size_exceeded", "生成的 PDF 超过体积上限。", file_index=file_index)
        return None, 0, _fail_payload(
            "office_convert_failed",
            f"第 {file_index + 1} 个文件未能生成有效的 PDF（可能包含空页或范围超出页数）。",
            file_index=file_index,
        )
    return out_pdf, pages, None


def process_job(zone: Path, job_dir: Path) -> str:
    """消费一个已原子交接的 Manifest v2 任务目录，返回结果状态码。"""
    job_id = job_dir.name
    work_dir = zone / "work" / job_id
    input_dir = work_dir / "input"
    _remove(work_dir)
    started = time.monotonic()

    cancelled_ack = False
    budget = None
    try:
        work_dir.mkdir(parents=True, exist_ok=True)
        try:
            job_dir.rename(input_dir)
        except FileNotFoundError:
            return "WITHDRAWN"

        if _is_cancelled(zone, job_id):
            cancelled_ack = True
            return "CANCELLED"

        manifest_path = input_dir / "job.json"
        if not manifest_path.is_file():
            _publish_result(zone, job_id, _fail_payload("invalid_manifest", "任务清单缺失。"))
            return "INVALID"

        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        operation = str(manifest.get("operation", ""))
        params = manifest.get("params") or {}
        files_meta = manifest.get("files") or []
        limits = manifest.get("budget") or {}
        budget = _Budget(work_dir, started, limits)
        budget.space(1)
        max_pages = min(DEFAULT_MAX_BATCH_PAGES, int(limits.get("max_pages", DEFAULT_MAX_BATCH_PAGES)))
        if budget.output <= 0:
            raise _LimitReached("output_size_exceeded")
        if max_pages <= 0:
            raise _LimitReached("page_limit_exceeded")

        if operation not in ALLOWED_OPERATIONS:
            _publish_result(zone, job_id, _fail_payload("unsupported_operation", "不支持的 Office 转换操作。"))
            return "UNSUPPORTED"
        if not files_meta:
            _publish_result(zone, job_id, _fail_payload("unsupported_file", "未提供待转换文件。"))
            return "NO_FILES"

        # LibreOffice 固定在 /tmp 建进程通信管道。镜像将其指向此链接，
        # 仅串行持有任务期间可写，所有实际文件仍在本作业目录内。
        (zone / PIPE_LINK).symlink_to(work_dir.relative_to(zone), target_is_directory=True)

        # 单件升级：doc_docx / xls_xlsx
        if operation in ("doc_docx", "xls_xlsx"):
            target_ext = "docx" if operation == "doc_docx" else "xlsx"
            target_mime = MIME_DOCX if operation == "doc_docx" else MIME_XLSX
            src = input_dir / str(files_meta[0]["filename"])
            flt = build_convert_filter(src.suffix, target_ext, {})
            outdir = work_dir / "out"
            profile = work_dir / "profile_00"
            st, _ = run_soffice(
                src, outdir, flt, profile, budget.deadline, zone, job_id,
                budget=budget, output_left=budget.output,
            )
            _remove(profile)
            if st == "CANCELLED" or _is_cancelled(zone, job_id):
                cancelled_ack = True
                return "CANCELLED"
            if st == "TIMEOUT":
                _publish_result(zone, job_id, _fail_payload("process_timeout", "格式升级超时，请重试。", file_index=0))
                return "TIMEOUT"
            out_file = outdir / f"{src.stem}.{target_ext}"
            ok_ox, err_code = _verify_ooxml_file(out_file, target_ext, budget.output)
            if st != "OK" or not ok_ox:
                _publish_result(
                    zone,
                    job_id,
                    _fail_payload(
                        err_code if err_code == "output_size_exceeded" else "office_convert_failed",
                        f"旧版文档升级为 {target_ext.upper()} 失败，请确认未加密且内容完整。",
                        file_index=0,
                    ),
                )
                return "FAILED"
            out_size = out_file.stat().st_size
            _publish_result(
                zone,
                job_id,
                {
                    "schema_version": 2,
                    "ok": True,
                    "output_filename": f"result.{target_ext}",
                    "output_mime": target_mime,
                    "output_extension": f".{target_ext}",
                    "output_bytes": out_size,
                    "page_count": None,
                    "item_count": 1,
                    "warnings": [],
                },
                output_file=out_file,
                budget=budget,
            )
            return "OK"

        # 单件转 PDF：word_pdf / excel_pdf / slides_pdf
        if operation in ("word_pdf", "excel_pdf", "slides_pdf"):
            src = input_dir / str(files_meta[0]["filename"])
            out_pdf, pages, err = _convert_single_to_pdf(
                src=src,
                ext=src.suffix,
                params=params,
                work_dir=work_dir,
                budget=budget,
                max_output_bytes=budget.output,
                zone=zone,
                job_id=job_id,
                file_index=0,
            )
            if (err is not None and err.get("error_code") == "cancelled_by_user") or _is_cancelled(zone, job_id):
                cancelled_ack = True
                return "CANCELLED"
            if err is not None or out_pdf is None:
                _publish_result(zone, job_id, err or _fail_payload("office_convert_failed", "转换失败。", file_index=0))
                return "FAILED"
            if pages > max_pages:
                raise _LimitReached("page_limit_exceeded")

            warnings = [
                {
                    "code": "office_layout_check",
                    "pages": [],
                    "message": "已完成 Office 转 PDF，如原稿使用特殊字体，请核对中文字体与分页效果。",
                }
            ]
            out_size = out_pdf.stat().st_size
            _publish_result(
                zone,
                job_id,
                {
                    "schema_version": 2,
                    "ok": True,
                    "output_filename": "result.pdf",
                    "output_mime": MIME_PDF,
                    "output_extension": ".pdf",
                    "output_bytes": out_size,
                    "page_count": pages,
                    "item_count": None,
                    "warnings": warnings,
                },
                output_file=out_pdf,
                budget=budget,
            )
            return "OK"

        # 批量转 PDF 并按 001.pdf, 002.pdf 打包 ZIP
        if operation == "office_batch":
            converted_pdfs: list[tuple[str, Path]] = []
            running_bytes = 0
            running_pages = 0
            for idx, meta in enumerate(files_meta):
                budget.index = idx
                budget.space(1)
                if running_bytes >= budget.output:
                    raise _LimitReached("output_size_exceeded")
                if running_pages >= max_pages:
                    raise _LimitReached("page_limit_exceeded")
                if _is_cancelled(zone, job_id):
                    cancelled_ack = True
                    return "CANCELLED"
                src = input_dir / str(meta["filename"])
                out_pdf, pages, err = _convert_single_to_pdf(
                    src=src,
                    ext=src.suffix,
                    params=params,
                    work_dir=work_dir,
                    budget=budget,
                    max_output_bytes=budget.output - running_bytes,
                    zone=zone,
                    job_id=job_id,
                    file_index=idx,
                )
                if (err is not None and err.get("error_code") == "cancelled_by_user") or _is_cancelled(zone, job_id):
                    cancelled_ack = True
                    return "CANCELLED"
                if err is not None or out_pdf is None:
                    _publish_result(
                        zone,
                        job_id,
                        err or _fail_payload("office_convert_failed", f"第 {idx + 1} 个文件转换失败。", file_index=idx),
                    )
                    return "FAILED"
                running_bytes += out_pdf.stat().st_size
                running_pages += pages
                if running_pages > max_pages:
                    raise _LimitReached("page_limit_exceeded")
                converted_pdfs.append((f"{idx + 1:03d}.pdf", out_pdf))

            if _is_cancelled(zone, job_id):
                cancelled_ack = True
                return "CANCELLED"

            zip_path = work_dir / "batch.zip"
            with (
                _ZipTarget(zip_path, budget, final=True) as target,
                zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as zf,
            ):
                for idx, (arcname, pdf_path) in enumerate(converted_pdfs):
                    budget.index = idx
                    zf.write(pdf_path, arcname=arcname)

            zip_size = zip_path.stat().st_size
            _publish_result(
                zone,
                job_id,
                {
                    "schema_version": 2,
                    "ok": True,
                    "output_filename": "result.zip",
                    "output_mime": MIME_ZIP,
                    "output_extension": ".zip",
                    "output_bytes": zip_size,
                    "page_count": running_pages,
                    "item_count": len(converted_pdfs),
                    "warnings": [
                        {
                            "code": "office_layout_check",
                            "pages": [],
                            "message": f"已完成 {len(converted_pdfs)} 份文档转换并按 001～{len(converted_pdfs):03d} 编号打包，建议核对分页与字体。",
                        }
                    ],
                },
                output_file=zip_path,
                budget=budget,
            )
            return "OK"

        _publish_result(zone, job_id, _fail_payload("unsupported_operation", "不支持的操作。"))
        return "UNSUPPORTED"
    except _LimitReached as exc:
        code = str(exc)
        if code == "cancelled_by_user" or _is_cancelled(zone, job_id):
            cancelled_ack = True
            return "CANCELLED"
        message = {
            "spool_full": "临时处理空间预算不足，请分批处理。",
            "output_size_exceeded": "生成文件超过输出体积上限，请分批处理。",
            "page_limit_exceeded": "转换页数超过上限，请分批处理。",
            "process_timeout": "任务累计处理时间已耗尽，请分批处理。",
        }[code]
        _publish_result(zone, job_id, _fail_payload(code, message, file_index=budget.index))
        return "SPOOL_FULL" if code == "spool_full" else "FAILED"
    except Exception as exc:
        log(f"error={type(exc).__name__}")
        if _is_cancelled(zone, job_id):
            cancelled_ack = True
            return "CANCELLED"
        _publish_result(zone, job_id, _fail_payload(
            "office_convert_failed", "Office 转换过程中发生异常，请重试。", file_index=budget.index if budget else 0,
        ))
        return "ERROR"
    finally:
        (zone / PIPE_LINK).unlink(missing_ok=True)
        _remove(work_dir)
        if cancelled_ack:
            _publish_cancelled(zone, job_id)
            log("status=CANCELLED")
        if budget:
            log(f"ms={int((time.monotonic() - started) * 1000)} peak_bytes={budget.peak} temp_limit={budget.temp}")


def pick_next_job(zone: Path) -> Path | None:
    """按 mtime 从早到晚选取一个合法的待处理任务目录，忽略 .tmp、.cancel 与非法名称。"""
    candidates: list[tuple[float, Path]] = []
    in_dir = zone / "in"
    if not in_dir.is_dir():
        return None
    for entry in os.scandir(in_dir):
        if not _JOB_ID_RE.match(entry.name):
            continue
        try:
            st = entry.stat(follow_symlinks=False)
        except FileNotFoundError:
            continue
        if stat.S_ISDIR(st.st_mode):
            candidates.append((st.st_mtime, Path(entry.path)))
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0])
    return candidates[0][1]


def recover(zone: Path) -> None:
    """启动时清理上次异常中断残留的 work 目录与临时 LibreOffice profile。"""
    (zone / PIPE_LINK).unlink(missing_ok=True)
    work_dir = zone / "work"
    if work_dir.is_dir():
        for entry in os.scandir(work_dir):
            if _JOB_ID_RE.match(entry.name):
                _publish_result(zone, entry.name, _fail_payload("office_convert_failed", "转换服务重启，请重新提交。"))
            _remove(Path(entry.path))


def run_once(zone: Path) -> str | None:
    heartbeat(zone)
    job_dir = pick_next_job(zone)
    if job_dir is None:
        return None
    return process_job(zone, job_dir)


def _on_term(_signum: int, _frame: Any) -> None:
    global _stop
    _stop = True


def serve(zone: Path) -> None:
    os.umask(0o007)
    signal.signal(signal.SIGTERM, _on_term)
    signal.signal(signal.SIGINT, _on_term)
    ensure_dirs(zone)
    recover(zone)
    log("started")
    while not _stop:
        try:
            if run_once(zone) is None:
                time.sleep(POLL_SECONDS)
        except Exception as exc:
            log(f"loop error={type(exc).__name__}")
            time.sleep(POLL_SECONDS)
    log("stopped")


def main(argv: list[str]) -> int:
    if argv == ["--check"]:
        return check_health(OFFICE_ZONE)
    if argv:
        print("用法：worker.py [--check]", file=sys.stderr)
        return 2
    serve(OFFICE_ZONE)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
