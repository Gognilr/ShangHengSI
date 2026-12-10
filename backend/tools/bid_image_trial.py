"""E2 独立于生产检查：在内存合成图像，仅比较字节与感知距离，不识别公章或投标人。"""
from hashlib import sha256
from io import BytesIO

import numpy as np
from PIL import Image, ImageDraw

# 本次小样本预先固定，不是生产阈值；不按金标重新挑选。
MAX_DISTANCE = 6


def _image(motif, recode=False):
    im = Image.new("L", (128, 96), 244)
    draw = ImageDraw.Draw(im)
    if motif == "图例":
        draw.polygon([(15, 72), (54, 19), (79, 66), (110, 38), (102, 79)], fill=40)
        draw.rectangle((20, 82, 93, 86), fill=80)
    elif motif == "圆印":
        draw.ellipse((29, 10, 102, 83), outline=27, width=5)
        draw.line([(42, 54), (65, 27), (86, 55), (55, 68)], fill=38, width=4)
    elif motif == "示意甲":
        draw.line([(11, 15), (65, 15), (65, 42), (95, 42), (95, 76), (29, 76)], fill=37, width=5)
        draw.rectangle((20, 36, 42, 59), outline=66, width=3)
    elif motif == "示意乙":
        draw.polygon([(18, 13), (53, 69), (106, 12)], fill=60)
        draw.line([(14, 80), (111, 80)], fill=30, width=6)
    else:
        raise ValueError("未知虚构图形")
    buf = BytesIO()
    if recode:
        im.save(buf, format="JPEG", quality=63)
    else:
        im.save(buf, format="PNG")
    return buf.getvalue()


def _phash(data):
    with Image.open(BytesIO(data)) as im:
        a = np.asarray(im.convert("L").resize((32, 32), Image.Resampling.LANCZOS), dtype=float)
    # 正交 DCT 的低频区；去掉直流分量，以其余 63 项的中位数分箱。
    n = np.arange(32, dtype=float) + 0.5
    basis = np.cos(np.pi / 32 * np.arange(8)[:, None] * n)
    basis[0] /= np.sqrt(2)
    ac = (basis @ a @ basis.T).ravel()[1:]
    return ac > np.median(ac)


def image_trial(cases):
    # 每行一个独立的虚构项目，规则只看到图像和已知同项目公版，不接触金标。
    out = []
    for project, left, right, recode, ref, useful in cases:
        a, b = _image(left), _image(right, recode)
        x, y = _phash(a), _phash(b)
        distance = int(np.count_nonzero(x != y))
        exact = sha256(a).digest() == sha256(b).digest()
        candidate = distance <= MAX_DISTANCE
        # 有同项目范本，两侧都能在范本上找到相近图时，降为公共来源参考。
        ref_hash = _phash(_image(ref)) if ref else None
        public = ref_hash is not None and all(np.count_nonzero(h != ref_hash) <= MAX_DISTANCE for h in (x, y))
        out.append({"项目": project, "字节相同": exact, "距离": distance, "近似候选": candidate,
                    "排公版后候选": bool(candidate and not public), "虚构人工标注值得核对": useful})
    return out
