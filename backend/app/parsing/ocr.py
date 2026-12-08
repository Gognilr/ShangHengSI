"""OCR（M3-04，SPEC 8.5，设计 docs/design/M3.md 第五节，open_questions Q-64）。

RapidOCR 引擎在进程内首次使用时创建一次并复用；调用方负责用 worker.ocr_slot() 互斥，这里不加锁。
创建引擎前先关闭 onnxruntime 的遥测。模型（PP-OCRv6 small 检测 / 识别 + v2.0 方向分类，V34-D-01）随锁定的
rapidocr 包进镜像；创建引擎时显式传入三个模型文件的路径，rapidocr 给了路径就不进入下载分支，运行时不联网。
文件的 SHA-256 登记在 deploy/models.yaml，由 model-check 核对。
日志只写行数和耗时，不写识别出的文字。
"""
import re
from dataclasses import dataclass

from app.parsing.docx import manual_clause_no

_CJK_END = re.compile(r"[一-鿿，。；：、？！（）“”‘’《》]")

_engine = None

# 包内模型文件（rapidocr/models/ 下），键为 rapidocr 的配置段。
MODEL_FILES = {
    "Det": "PP-OCRv6_det_small.onnx",
    "Rec": "PP-OCRv6_rec_small.onnx",
    "Cls": "ch_ppocr_mobile_v2.0_cls_mobile.onnx",
}


def model_paths() -> dict:
    """{配置段: 包内模型文件路径}。只定位文件，不导入 rapidocr（避免加载其依赖）。"""
    import importlib.util
    from pathlib import Path

    root = Path(importlib.util.find_spec("rapidocr").origin).parent / "models"
    return {k: root / v for k, v in MODEL_FILES.items()}


@dataclass
class OcrLine:
    text: str
    bbox: list[float]  # [x0, top, x1, bottom]，输入图片的像素坐标
    conf: float


def tuning() -> tuple[bool, int]:
    """(是否启用 CPU 调优, intra-op 线程数；0 为 onnxruntime 默认)。

    OCR_TUNING=off 回退到 3.6.4 的做法（onnxruntime 默认线程、允许自旋、不清零非正规数）。
    OCR_THREADS 留空取可用逻辑核数的一半：满核反而慢（本机 i5-13400 16 线程时 4～6 最快，服务器 28 核 Xeon 14 最快）。
    """
    import os

    on = os.environ.get("OCR_TUNING", "on").strip().lower() not in ("off", "0", "false", "no")
    raw = os.environ.get("OCR_THREADS", "").strip()
    if raw:
        return on, max(0, int(raw))
    if not on:
        return on, 0
    return on, max(1, len(os.sched_getaffinity(0)) // 2)


def _tuned_session_options():
    """给 rapidocr 创建的三个 onnxruntime 会话追加选项（rapidocr 已锁定 3.10.0，只包一层它的 _init_sess_opts）。

    set_denormal_as_zero：PP-OCRv6_det_small 有 10% 的权重是非正规浮点数（RapidOCR #743），CPU 遇到它们走慢路径；
    清零后输出逐位一致（V36-perf 在 100 页真实标书上逐节点核对），Det 约快一倍。只作用于线程池，单线程时无效。
    allow_spinning=0：空闲线程不自旋，速度不变而 CPU 时间约减半，少和实体识别、转写、翻译抢核。
    """
    from rapidocr.inference_engine.onnxruntime.main import OrtInferSession

    if getattr(OrtInferSession, "_aireview_tuned", False):
        return
    orig = OrtInferSession._init_sess_opts

    def init(cfg):
        opts = orig(cfg)
        opts.add_session_config_entry("session.set_denormal_as_zero", "1")
        opts.add_session_config_entry("session.intra_op.allow_spinning", "0")
        return opts

    OrtInferSession._init_sess_opts = staticmethod(init)
    OrtInferSession._aireview_tuned = True


def _get_engine():
    global _engine
    if _engine is None:
        import onnxruntime

        onnxruntime.disable_telemetry_events()
        from rapidocr import RapidOCR

        params = {"Global.log_level": "warning"}
        params.update({f"{k}.model_path": str(v) for k, v in model_paths().items()})
        on, threads = tuning()
        if threads:
            params["EngineConfig.onnxruntime.intra_op_num_threads"] = threads
        if on:
            _tuned_session_options()
        _engine = RapidOCR(params=params)
    return _engine


def recognize(image) -> list[OcrLine]:
    """识别 PIL 图片，返回文字行（空文字的行丢弃），bbox 为四点框的外接矩形。"""
    import numpy as np

    arr = np.array(image.convert("RGB"))[:, :, ::-1]  # RGB → BGR
    result = _get_engine()(arr)
    if result.boxes is None:  # 未检测到文字
        return []
    lines: list[OcrLine] = []
    for box, text, score in zip(result.boxes.tolist(), result.txts, result.scores):
        text = (text or "").strip()
        if not text:
            continue
        xs, ys = [p[0] for p in box], [p[1] for p in box]
        lines.append(
            OcrLine(text=text, bbox=[float(min(xs)), float(min(ys)), float(max(xs)), float(max(ys))], conf=float(score))
        )
    return lines


def join_text(parts: list[str]) -> str:
    """两侧都是汉字或中文标点时直接相连，否则以一个空格相连。"""
    out = parts[0]
    for nxt in parts[1:]:
        out += ("" if _CJK_END.match(out[-1]) and _CJK_END.match(nxt[0]) else " ") + nxt
    return out


# 扫描软件加在每页的水印（问题 14）：整行丢掉
_WATERMARK = re.compile(r"(?i)扫描全能王|全能扫描王|CamScanner|夸克扫描|扫描王|由.{0,8}扫描创建|Scanned\s+(?:with|by)|轻闪扫描")
# 签字栏标签（问题 14、17）：其后 OCR 低置信的 1～3 字多为手写签名，识读结果是乱字
_SIGN_LABEL = re.compile(r"(?:签字|签名|签章|签署|代表人|授权代表|委托代理人|负责人|经办人)(?:[（(][^）)]{0,8}[）)])?[：:]?\s*$")
_SIGN_VALUE = re.compile(r"^(.*?(?:签字|签名|签章|签署|代表人|授权代表|委托代理人|负责人|经办人)(?:[（(][^）)]{0,8}[）)])?[：:]\s*)"
                         r"([^\s，。；：:、（）()]{1,3})\s*$")
SIGN_MARK = "〔签字处请看原件〕"
_ADDR_LABEL = re.compile(r"^(?:.{0,6})(?:地址|住所|地点|通讯地址|注册地址|联系地址|收货地址)[：:]")


def unclear_signature_only(text: str) -> bool:
    if SIGN_MARK not in text:
        return False
    label = text.replace(SIGN_MARK, "").strip()
    return not label or bool(_SIGN_LABEL.fullmatch(label))


def clean_lines(lines: list[OcrLine], low_conf: float) -> list[OcrLine]:
    """合并为块之前的行级清理：去扫描软件水印；签字栏后低置信的 1～3 字换成提示，不当作人名、也不外发乱字。"""
    out = [ln for ln in lines if not _WATERMARK.search(ln.text)]
    for ln in out:
        if ln.conf >= low_conf:
            continue
        if m := _SIGN_VALUE.match(ln.text):
            ln.text = m.group(1) + SIGN_MARK
            continue
        if len(re.sub(r"[\s\W_]", "", ln.text)) <= 3:
            h = ln.bbox[3] - ln.bbox[1]
            left = [o for o in out if o is not ln and o.bbox[2] <= ln.bbox[0] + h
                    and min(o.bbox[3], ln.bbox[3]) - max(o.bbox[1], ln.bbox[1]) > 0.3 * h]
            if left and _SIGN_LABEL.search(max(left, key=lambda o: o.bbox[2]).text):
                ln.text = SIGN_MARK
    return out


def merge_lines(lines: list[OcrLine], min_gap: float = 3.0) -> list[list[OcrLine]]:
    """文本行合并为块（PDF 扫描页与图片共用）。

    规则与 PDF 文字页相同：行间距 ≤ max(min_gap, 0.6 × 上一行高度)，且下一行不以条款编号开头；
    与上一行纵向重叠过半（同一行上的左右两段）时另起一块。min_gap 与 bbox 同单位。
    横向与上一行完全不重叠的行另起一块（页角水印、右侧日期不并入正文）。
    地址续行（问题 17）：块首是地址标签、上一行没有以句读结束、本行不带冒号时，行距放宽到 1.2 倍行高，地址拼完整再识别。
    """
    blocks: list[list[OcrLine]] = []
    for ln in sorted(lines, key=lambda d: (d.bbox[1], d.bbox[0])):
        if blocks:
            prev = blocks[-1][-1]
            prev_h = prev.bbox[3] - prev.bbox[1]
            gap = ln.bbox[1] - prev.bbox[3]
            limit = max(min_gap, 0.6 * prev_h)
            if (_ADDR_LABEL.match(blocks[-1][0].text) and not re.search(r"[。；;：:]$", prev.text)
                    and not re.search(r"[：:]", ln.text)):
                limit = max(limit, 1.2 * prev_h)
            x_overlap = min(ln.bbox[2], prev.bbox[2]) > max(ln.bbox[0], prev.bbox[0])
            if -0.5 * prev_h <= gap <= limit and x_overlap and manual_clause_no(ln.text) is None:
                blocks[-1].append(ln)
                continue
        blocks.append([ln])
    return blocks


def block_of(block: list[OcrLine]) -> tuple[str, list[float], float]:
    """块 → (文字, 外接 bbox, 置信度)。

    块置信度取最低一行（V34-D-01）：PP-OCRv6 的分数整体偏高，平均会把一行明显错读的数字摊平到阈值以上。
    """
    text = join_text([ln.text for ln in block])
    bbox = [
        round(min(b.bbox[0] for b in block), 2), round(min(b.bbox[1] for b in block), 2),
        round(max(b.bbox[2] for b in block), 2), round(max(b.bbox[3] for b in block), 2),
    ]
    return text, bbox, round(min(b.conf for b in block), 4)


_COL_MIN_LINES = 4
_COL_BAND_L = 0.35
_COL_BAND_R = 0.65
_SEAM_NOISE_L = 0.48
_SEAM_NOISE_R = 0.52
_SIGN_TAIL_KW = re.compile(r"签字|签名|签章|盖章|法定代表|授权代表|委托代理|日期|甲方|乙方|发包人|承包人")


def split_two_columns(
    lines: list,
    page_width: float,
    page_height: float,
    *,
    get_bbox=None,
    get_text=None,
) -> tuple[list, list, list, list, float] | None:
    """确定性 XY-Cut 栏缝投影（V38-S-02）：检测双栏正文，返回 (跨栏顶行, 左栏行, 右栏行, 跨栏底行, split_x)。

    条件：
    1. 先过滤中缝（48%–52%）单字印章噪点（仅不阻断栏缝检测，仍保留在对应栏中输出）；
    2. 页面中部（35%–65%）存在无跨栏文字块穿过的空白带（宽度 ≥ max(6, 1.2% 页宽)）；
    3. 左右两侧各 ≥ 4 行独立正文且纵向重叠；
    4. 底部签章左右并排（位于页尾且行数少或为签字栏）保持原顺序，返回 None。
    """
    if len(lines) < _COL_MIN_LINES * 2 or page_width <= 0 or page_height <= 0:
        return None
    if get_bbox is None:
        get_bbox = lambda ln: ln.bbox  # noqa: E731
    if get_text is None:
        get_text = lambda ln: ln.text  # noqa: E731

    entries = [(ln, get_bbox(ln), re.sub(r"\s+", "", get_text(ln) or "")) for ln in lines]
    band_l, band_r = page_width * _COL_BAND_L, page_width * _COL_BAND_R
    seam_l, seam_r = page_width * _SEAM_NOISE_L, page_width * _SEAM_NOISE_R

    def _is_mid_noise(box, txt: str) -> bool:
        cx = (box[0] + box[2]) / 2
        return seam_l <= cx <= seam_r and len(txt) <= 1

    clean = [(ln, b, t) for ln, b, t in entries if not _is_mid_noise(b, t)]
    if len(clean) < _COL_MIN_LINES * 2:
        return None

    # 初步分离明显跨栏宽行（宽度 > 45% 页宽且跨过中轴 42%–58%，或位于页顶/页底 12% 且落入中部 35%–65%）
    spanning: list[tuple] = []
    candidates: list[tuple] = []
    for item in clean:
        _ln, b, _t = item
        w = b[2] - b[0]
        cy = (b[1] + b[3]) / 2
        cross_center = b[0] < page_width * 0.42 and b[2] > page_width * 0.58 and w > page_width * 0.45
        edge_span = (cy <= page_height * 0.12 or cy >= page_height * 0.88) and b[0] < band_r and b[2] > band_l
        if cross_center or edge_span:
            spanning.append(item)
        else:
            candidates.append(item)

    if len(candidates) < _COL_MIN_LINES * 2:
        return None

    # 计算候选行在 [band_l, band_r] 内的 X 轴占用区间，找出最大空白带
    occupied = sorted(
        (max(band_l, b[0]), min(band_r, b[2]))
        for _ln, b, _t in candidates
        if b[2] > band_l and b[0] < band_r
    )
    merged_occ: list[list[float]] = []
    for lo, hi in occupied:
        if merged_occ and lo <= merged_occ[-1][1]:
            merged_occ[-1][1] = max(merged_occ[-1][1], hi)
        else:
            merged_occ.append([lo, hi])

    gaps: list[tuple[float, float]] = []
    cursor = band_l
    for lo, hi in merged_occ:
        if lo > cursor:
            gaps.append((cursor, lo))
        cursor = max(cursor, hi)
    if band_r > cursor:
        gaps.append((cursor, band_r))

    min_gap_w = max(6.0, page_width * 0.012)
    valid_gaps = [g for g in gaps if g[1] - g[0] >= min_gap_w]
    if not valid_gaps:
        return None

    # 优先选最宽且靠近页面中轴的空白带
    gap_l, gap_r = max(valid_gaps, key=lambda g: (g[1] - g[0]) - 0.15 * abs((g[0] + g[1]) / 2 - page_width / 2))
    split_x = (gap_l + gap_r) / 2

    left_cands = [it for it in candidates if it[1][2] <= split_x]
    right_cands = [it for it in candidates if it[1][0] >= split_x]
    if len(left_cands) < _COL_MIN_LINES or len(right_cands) < _COL_MIN_LINES:
        return None

    l_top, l_bot = min(it[1][1] for it in left_cands), max(it[1][3] for it in left_cands)
    r_top, r_bot = min(it[1][1] for it in right_cands), max(it[1][3] for it in right_cands)
    y_ov = min(l_bot, r_bot) - max(l_top, r_top)
    min_h = min(l_bot - l_top, r_bot - r_top)
    if y_ov <= 0 or (min_h > 0 and y_ov < 0.25 * min_h):
        return None

    body_top = min(l_top, r_top)
    body_bot = max(l_bot, r_bot)

    # 若存在跨栏文字块穿过双栏主体内部，则不构成贯通栏缝
    for _ln, b, _t in spanning:
        cy = (b[1] + b[3]) / 2
        if body_top < cy < body_bot:
            return None

    # 底部签章左右并排防护：全部位于页尾签字栏区域且行数少或含签字栏特征时保持既有顺序
    if body_top >= page_height * 0.70:
        if len(left_cands) < 6 and len(right_cands) < 6:
            return None
        sign_hits = sum(1 for _ln, _b, t in left_cands + right_cands if _SIGN_TAIL_KW.search(t))
        if sign_hits >= 2:
            return None

    top_lines, left_lines, right_lines, bottom_lines = [], [], [], []
    for ln, b, _t in entries:
        cx = (b[0] + b[2]) / 2
        cy = (b[1] + b[3]) / 2
        if b[3] <= body_top + 2.0 and (b[0] < split_x < b[2] or cy < body_top):
            top_lines.append(ln)
        elif b[1] >= body_bot - 2.0 and (b[0] < split_x < b[2] or cy > body_bot):
            bottom_lines.append(ln)
        elif cx < split_x:
            left_lines.append(ln)
        else:
            right_lines.append(ln)
    return top_lines, left_lines, right_lines, bottom_lines, split_x
