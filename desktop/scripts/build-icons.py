"""从衡线矢量源重生成安装包图标；维护时需 Inkscape，不是构建依赖。"""

from pathlib import Path
from struct import pack
from subprocess import run
from tempfile import TemporaryDirectory


icons = Path(__file__).resolve().parents[1] / "src-tauri" / "icons"
# 首帧是 Tauri 用的运行期/托盘默认图；Windows 安装程序和资源管理器按实际尺寸选帧。
sizes = (256, 16, 20, 24, 32, 40, 48, 64, 96, 128)
with TemporaryDirectory() as temporary:
    frames = {}
    for size in (*sizes, 512):
        source = icons / ("icon-small.svg" if size <= 24 else "icon.svg")
        output = Path(temporary) / f"{size}.png"
        run(["inkscape", str(source), f"--export-width={size}", f"--export-filename={output}"], check=True)
        frames[size] = output.read_bytes()

(icons / "icon.png").write_bytes(frames[512])
(icons / "128x128.png").write_bytes(frames[128])
offset = 6 + len(sizes) * 16
entries = []
for size in sizes:
    dim = size % 256  # ICO 用 0 表示 256。
    length = len(frames[size])
    entries.append(pack("<4B2H2I", dim, dim, 0, 0, 1, 32, length, offset))
    offset += length
(icons / "icon.ico").write_bytes(pack("<3H", 0, 1, len(sizes)) + b"".join(entries) + b"".join(frames[size] for size in sizes))
