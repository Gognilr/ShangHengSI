"""只将正式目录中与目标版本精确匹配的一份说明写入构建目录的运维手册。"""
import json
import sys
from pathlib import Path


def stamp(version, catalog, manual):
    entries = [r for r in json.loads(catalog.read_text(encoding="utf-8")) if r["version"] == version]
    if not entries:
        return  # 旧包/无说明版本：界面明确显示未随包提供，不能借用其他版本。
    if len(entries) != 1:
        raise ValueError("同版本公告不唯一")
    r = entries[0]
    text = "\n".join([r["title"], *(item["title"]+"："+item["detail"] for item in r["changes"])])
    if not 0 < len(text) <= 1600:
        raise ValueError("本版公告为空或过长")
    note = json.dumps({"version":version, "text":text}, ensure_ascii=False, separators=(",", ":"))
    marker = ("<!-- shsi-release-note-v1 "+note.replace("<","\\u003c").replace(">","\\u003e")+" -->\n").encode()
    if len(marker) > 8192:
        raise ValueError("公告编码过长")
    manual.write_bytes(marker+manual.read_bytes())


if __name__ == "__main__":
    stamp(sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3]))
