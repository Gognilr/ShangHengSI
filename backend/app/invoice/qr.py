"""票面二维码（设计第三节、第八节）：只取号码、日期、金额用于核对，不覆盖其他来源。

用 opencv 自带的解码器（运行镜像已有 opencv-python-headless），不新增依赖。二维码内容不写日志。
"""
import re

from app.invoice.model import Qr, norm_date, parse_money

_ROI_PAD = 16


def parse(content: str) -> Qr | None:
    """“01,32,,24112000000012345678,100.00,20241101,,ABCD”：8 段逗号分隔，第一段 01。"""
    parts = [p.strip() for p in (content or "").split(",")]
    if len(parts) < 6 or parts[0] != "01" or not re.fullmatch(r"\d{8,20}", parts[3]):
        return None
    m = re.fullmatch(r"(\d{4})-?(\d{2})-?(\d{2})", parts[5])
    return Qr(kind_code=parts[1], code=parts[2], number=parts[3], amount=parse_money(parts[4]),
              date=norm_date(*m.groups()) if m else None)


def _detect_raw(arr, det_qr, det_aruco, *, scale: float, factor: float = 1.0,
                offset_x: float = 0.0, offset_y: float = 0.0, pad: float = 0.0) -> list[Qr]:
    import cv2

    found: list[Qr] = []

    def add(text: str, pts) -> None:
        q = parse(text)
        if q is None:
            return
        if pts is not None:
            coords = pts.reshape(-1, 2)
            cx = (float(coords[:, 0].mean()) / factor - pad + offset_x) / scale
            cy = (float(coords[:, 1].mean()) / factor - pad + offset_y) / scale
            q.cx, q.cy = cx, cy
        found.append(q)

    for det in (det_qr, det_aruco):
        if det is None:
            continue
        try:
            ok, texts, points, _ = det.detectAndDecodeMulti(arr)
        except cv2.error:
            ok, texts, points = False, (), None
        if ok and points is not None:
            for text, pts in zip(texts, points):
                add(text, pts)
        if found:
            break
        try:
            text, pts, _ = det.detectAndDecode(arr)
        except cv2.error:
            text, pts = "", None
        if text:
            add(text, pts)
        if found:
            break
    return found


def _dedupe(found: list[Qr]) -> list[Qr]:
    seen, out = set(), []
    for q in found:
        if q.number not in seen:
            seen.add(q.number)
            out.append(q)
    return out


def decode(image, scale: float = 1.0) -> list[Qr]:
    """在 PIL 图片上找发票二维码；中心点坐标除以 scale（PDF 页换算回 PDF 点）。

    原图快速路径未命中时，针对手机低分辨率拍照/压缩截图自动做四角 ROI 裁剪、留白、放大与二值化增强。
    """
    import cv2
    import numpy as np

    arr = np.asarray(image.convert("L"))
    det_qr = cv2.QRCodeDetector()
    det_aruco = cv2.QRCodeDetectorAruco() if hasattr(cv2, "QRCodeDetectorAruco") else None

    found = _detect_raw(arr, det_qr, det_aruco, scale=scale)
    if found:
        return _dedupe(found)

    h, w = arr.shape[:2]
    if h < 40 or w < 40:
        return []

    # 发票二维码常见位置：左上角（数电/增值税）、右侧中部（铁路电子客票）、整图、右上角。
    candidates: list[tuple[float, float, int, object]] = [
        (0.0, 0.0, _ROI_PAD, arr[:max(40, int(h * 0.48)), :max(40, int(w * 0.38))]),
        (float(int(w * 0.62)), float(int(h * 0.24)), _ROI_PAD,
         arr[int(h * 0.24):max(int(h * 0.24) + 40, int(h * 0.82)), int(w * 0.62):]),
    ]
    if max(h, w) <= 2400:
        candidates.append((0.0, 0.0, 0, arr))
    candidates.append((float(int(w * 0.62)), 0.0, _ROI_PAD, arr[:max(40, int(h * 0.48)), int(w * 0.62):]))

    for ox, oy, pad, roi in candidates:
        if roi.size == 0:
            continue
        base = cv2.copyMakeBorder(roi, pad, pad, pad, pad, cv2.BORDER_CONSTANT, value=255) if pad else roi
        # 局部小图允许放大到 3 倍；整图仅放大到 2 倍以控制 CPU/内存开销。
        factors = (2.0, 3.0) if pad or max(base.shape[:2]) <= 1200 else (2.0,)
        for factor in factors:
            up = cv2.resize(base, None, fx=factor, fy=factor, interpolation=cv2.INTER_CUBIC)
            for variant in (
                up,
                cv2.adaptiveThreshold(up, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 31, 7),
                cv2.adaptiveThreshold(up, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 21, 5),
                cv2.threshold(up, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)[1],
                cv2.addWeighted(up, 1.8, cv2.GaussianBlur(up, (0, 0), 1.5), -0.8, 0),
            ):
                found = _detect_raw(variant, det_qr, det_aruco, scale=scale, factor=factor,
                                    offset_x=ox, offset_y=oy, pad=float(pad))
                if found:
                    return _dedupe(found)
    return []
