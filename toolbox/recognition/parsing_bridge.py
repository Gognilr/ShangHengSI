"""同源纯解析模块加载桥接与 RapidOCR 模型 SHA-256 校验。

运行隔离约定：
- 在独立的 `shangheng-toolbox-recognition` 镜像中，Dockerfile 仅将主站
  `backend/app/parsing/` 下 6 个无业务依赖的纯模块（model、clause_no、ocr、
  ocr_table、image、pdf）精确拷贝到 `/srv/toolbox-recognition/parsing_core/`，
  绝不拷贝主站整树或导入任何配置、数据库、密钥、脱敏、审计模块。
- 在开发与测试环境中（未打包镜像、直接挂载仓库运行时），优先加载 `parsing_core`，
  不存在时回退加载仓库内同一份 `backend/app/parsing/` 源文件，保证单一数据源。
"""
from __future__ import annotations

import hashlib
import importlib
import sys
from pathlib import Path
from typing import Any

# 与 deploy/models.yaml 中 id="ocr" 登记的 SHA-256 严格一致（V34-D-01，rapidocr==3.10.0）
EXPECTED_OCR_MODEL_SHA256: dict[str, str] = {
    "PP-OCRv6_det_small.onnx": "090f04abcd9d9a7498bc4ebf677e4cb9bdce1fe4197ddb7e529f1ef44e1ff94f",
    "PP-OCRv6_rec_small.onnx": "6f327246b50388f3c176ae304bd95767ea6dc0c9ae92153ef8cbe210b3c14884",
    "ch_ppocr_mobile_v2.0_cls_mobile.onnx": "e47acedf663230f8863ff1ab0e64dd2d82b838fceb5957146dab185a89d6215c",
}


class ParsingBundle:
    """统一暴露同源纯解析模块集合。"""

    def __init__(self, pkg_prefix: str) -> None:
        self.pkg_prefix = pkg_prefix
        self.model = importlib.import_module(f"{pkg_prefix}.model")
        self.clause_no = importlib.import_module(f"{pkg_prefix}.clause_no")
        self.ocr = importlib.import_module(f"{pkg_prefix}.ocr")
        self.ocr_table = importlib.import_module(f"{pkg_prefix}.ocr_table")
        self.image = importlib.import_module(f"{pkg_prefix}.image")
        self.pdf = importlib.import_module(f"{pkg_prefix}.pdf")


_BUNDLE: ParsingBundle | None = None


def load_parsing() -> ParsingBundle:
    """加载同源纯解析模块（独立镜像优先走 parsing_core，仓库测试回退 app.parsing）。"""
    global _BUNDLE
    if _BUNDLE is not None:
        return _BUNDLE

    here = Path(__file__).resolve().parent
    for candidate_root in (here, here.parent):
        if (candidate_root / "parsing_core" / "ocr.py").is_file():
            if str(candidate_root) not in sys.path:
                sys.path.insert(0, str(candidate_root))
            _BUNDLE = ParsingBundle("parsing_core")
            return _BUNDLE

    try:
        _BUNDLE = ParsingBundle("parsing_core")
        return _BUNDLE
    except ImportError:
        pass

    repo_backend = here.parent.parent / "backend"
    if repo_backend.is_dir() and str(repo_backend) not in sys.path:
        sys.path.insert(0, str(repo_backend))
    _BUNDLE = ParsingBundle("app.parsing")
    return _BUNDLE


def verify_ocr_models() -> dict[str, dict[str, Any]]:
    """逐一核对 RapidOCR 包内 3 个模型文件的存在性与 SHA-256 摘要，不触发联网下载。"""
    bundle = load_parsing()
    paths = bundle.ocr.model_paths()
    report: dict[str, dict[str, Any]] = {}
    for section, path in paths.items():
        p = Path(path)
        filename = p.name
        expected = EXPECTED_OCR_MODEL_SHA256.get(filename)
        if not p.is_file():
            raise RuntimeError(f"missing_ocr_model:{filename}")
        digest = hashlib.sha256(p.read_bytes()).hexdigest()
        if expected and digest != expected:
            raise RuntimeError(f"ocr_model_sha256_mismatch:{filename}")
        report[section] = {
            "filename": filename,
            "sha256": digest,
            "bytes": p.stat().st_size,
        }
    return report
