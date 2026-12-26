"""DOCX 解析（SPEC 8.3，设计 docs/design/M2.md 第四节）。

按“接受全部修订”后的文本输出节点：w:ins、w:moveTo 中的文字计入，w:del、w:moveFrom 中的文字不计入；
段落标记被删除的段落并入下一段；被删除的表格行、单元格不生成节点。
另按“拒绝全部修订”取每个正文节点的文字（V35-D-02，text_before，与接受后的文字不同时才有值），供多稿对比判断改动是否留痕：
w:del、w:moveFrom 计入，w:ins、w:moveTo 不计入；接受后为空的段落、被删除的表格行，其拒绝后的文字并入下一个正文节点。

位置编号（SPEC 8.2、open_questions Q-15、Q-40）：
  正文段落 F{n}-P{段}，只给生成了节点的段落编号；正文表格 F{n}-T{表}-R{行}-C{列}，表号按正文顶层表格顺序，
  列号按网格列计（gridSpan 占多列，gridBefore 跳过前面的列）；嵌套表格在外层单元格编号后追加 -T{表}-R{行}-C{列}；
  页眉 F{n}-H{段}、页脚 F{n}-FT{段}（每个非空段落一个节点）；批注 F{n}-CM{条}、文本框 F{n}-TB{个}（每条、每个一个节点）。
  正文内嵌图片（V35-C-01）不在这里出节点，按出现顺序列入 ParsedFile.images（紧跟的节点序号与所在段落），
  由 parsing/docx_images 筛出证照尺寸的图片后 OCR，节点 F{n}-IM{张}-B{块} / -IM{张}-T{表}-R{行}-C{列}。

节点顺序：页眉、页脚、正文（批注和文本框紧跟在所在段落或单元格之后，嵌套表格紧跟在外层单元格之后）、
没有在正文中引用的批注。

安全：XML 一律不加载 DTD、不解析实体、不联网；含 DOCTYPE 的部件按损坏处理。
解析失败只抛出 ParseError，消息是固定的中文原因，不含原文和异常消息。
"""
import posixpath
import re
import zipfile
from dataclasses import dataclass, field, replace
from io import BytesIO

from lxml import etree

from app.parsing.model import (
    DocxGrid, DocxGridCell, DocxGridRow, DocxGridTable, DocxImage, ParsedFile, ParsedNode, ParseError, strip_invisible,
)

PARSER_VERSION = "docx-5"  # 正文表格逻辑网格

# 与上传检查（SPEC 17.6）相同的解压上限；这里再查一次，不依赖调用方
MAX_ARCHIVE_BYTES = 200 * 1024 * 1024
MAX_ARCHIVE_ENTRIES = 10000
MAX_LOC_LENGTH = 64  # doc_nodes.loc varchar(64)
MAX_CLAUSE_LENGTH = 32  # doc_nodes.clause_no varchar(32)
# 嵌套表格加上“-R行-C列”后 loc 可能超长：为行号、列号预留的长度，超出时把更深的嵌套表格文字并入外层单元格
_ROW_COL_RESERVE = 16

MSG_CORRUPT = "文件已损坏或不是有效的 Word 文档（.docx），无法解析"
MSG_ENCRYPTED = "文件已加密或是旧版 Word 格式，请取消密码保护并另存为 .docx 后重新上传"
MSG_TOO_LARGE = "文件解压后过大，无法解析"

WARN_REVISIONS = "检测到修订痕迹，按接受修订后的文本审核"
WARN_HEADER_FOOTER = "页眉页脚未参与 AI 审核"
WARN_COMMENTS = "批注未参与 AI 审核"
WARN_TEXTBOXES = "文本框未参与 AI 审核"
WARN_NOTES = "脚注和尾注未参与 AI 审核"
WARN_EMBEDDED = "文件中有 {count} 个图片或嵌入对象未参与 AI 审核；如有扫描附件，请另存为 PDF 或图片一并上传"
_IMAGE_REL = "/image"
WARN_EMPTY = "未提取到正文文字"

_OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"  # 加密的 docx 和 .doc 都是 OLE 复合文档

_W_NAMESPACES = (
    "http://schemas.openxmlformats.org/wordprocessingml/2006/main",  # Transitional
    "http://purl.oclc.org/ooxml/wordprocessingml/main",  # Strict
)
_REL_ID_ATTRS = (
    "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id",
    "{http://purl.oclc.org/ooxml/officeDocument/relationships}id",
)
_MATH_T = (
    "{http://schemas.openxmlformats.org/officeDocument/2006/math}t",
    "{http://purl.oclc.org/ooxml/officeDocument/math}t",
)
_MC = "http://schemas.openxmlformats.org/markup-compatibility/2006"
_MC_AC = f"{{{_MC}}}AlternateContent"
_MC_CHOICE = f"{{{_MC}}}Choice"
_MC_FALLBACK = f"{{{_MC}}}Fallback"
_EMBED_ATTRS = (
    "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}embed",
    "{http://purl.oclc.org/ooxml/officeDocument/relationships}embed",
)
_PKG_REL = "{http://schemas.openxmlformats.org/package/2006/relationships}Relationship"
_CHECKBOX_SYMBOLS = {
    "wingdings": {0xA8: "□", 0xFD: "☒", 0xFE: "☑"},
    "wingdings 2": {0xA3: "□", 0x51: "☒", 0x52: "☑"},
}
_NUMERIC_UNIT = r'(?:万(?:元)?|亿(?:元)?|元|美元|欧元|人民币|[%％‰]|天|日|月|年|台|吨|千克|克|公斤|米|件|套|个|小时|秒)'
MULTILEVEL_NUMBER = rf'\d{{1,3}}(?:[.．]\d{{1,3}})+[.．]?(?=\s)(?!\s+{_NUMERIC_UNIT}(?=$|[\s，,。.;；、]))'

# 不带自动编号时从段首提取 clause_no：“第X条”或“X.Y”（可多级，每级 1–3 位数字）。
# 多级编号后必须有空白，避免把金额、期限、比率当成条款号。
_MANUAL_CLAUSE = re.compile(
    rf"^\s*(?:(第[0-9０-９一二三四五六七八九十百千零〇两]+条)|({MULTILEVEL_NUMBER}))"
)
_LVL_PLACEHOLDER = re.compile(r"%([1-9])")


def parse_docx(data: bytes, file_seq: int, track: bool = False, *, preserve_whitespace: bool = False) -> ParsedFile:
    """解析 DOCX。file_seq 从 1 开始；track 开启时附带原 XML 段落，节点与版本不变。"""
    try:
        return _DocxParser(data, file_seq, track=track, preserve_whitespace=preserve_whitespace).parse()
    except ParseError:
        raise
    except Exception:  # noqa: BLE001  任何其他异常都视为文件损坏；不带异常消息，避免原文片段外泄
        raise ParseError(MSG_CORRUPT) from None


# ---------------------------------------------------------------- 编号格式


_CN_DIGITS = "零一二三四五六七八九"
_CN_UNITS = ("", "十", "百", "千")
_CN_LEGAL_DIGITS = "零壹贰叁肆伍陆柒捌玖"
_CN_LEGAL_UNITS = ("", "拾", "佰", "仟")
_TIANGAN = "甲乙丙丁戊己庚辛壬癸"
_DIZHI = "子丑寅卯辰巳午未申酉戌亥"
_ROMAN = ((1000, "M"), (900, "CM"), (500, "D"), (400, "CD"), (100, "C"), (90, "XC"),
          (50, "L"), (40, "XL"), (10, "X"), (9, "IX"), (5, "V"), (4, "IV"), (1, "I"))


def _chinese_number(n: int, *, legal: bool = False) -> str:
    """中文计数：1→一，10→十，11→十一，101→一百零一，1010→一千零一十；legal 为大写（壹拾）。"""
    if n < 0 or n >= 10**8:
        return str(n)
    digits = _CN_LEGAL_DIGITS if legal else _CN_DIGITS
    units = _CN_LEGAL_UNITS if legal else _CN_UNITS
    if n == 0:
        return "零" if legal else "〇"

    def below_10000(x: int) -> str:
        out, zero = "", False
        for i in (3, 2, 1, 0):
            d = x // 10**i % 10
            if d == 0:
                zero = bool(out)
            else:
                if zero:
                    out += digits[0]
                    zero = False
                out += digits[d] + units[i]
        return out

    high, low = divmod(n, 10000)
    if high:
        text = below_10000(high) + "万"
        if low:
            text += (digits[0] if low < 1000 else "") + below_10000(low)
    else:
        text = below_10000(low)
    if not legal and text.startswith("一十"):
        text = text[1:]
    return text


def _roman(n: int) -> str:
    if not 0 < n < 4000:
        return str(n)
    out = ""
    for value, letters in _ROMAN:
        while n >= value:
            out += letters
            n -= value
    return out


def format_number(fmt: str, n: int) -> str:
    """按 numFmt 把计数值 n 转成编号文字。不认识的格式按 decimal 处理。"""
    if fmt == "none":
        return ""
    if fmt in ("upperRoman", "lowerRoman"):
        text = _roman(n)
        return text if fmt == "upperRoman" else text.lower()
    if fmt in ("upperLetter", "lowerLetter"):
        if n < 1:
            return str(n)
        # Word 的字母编号：A…Z，然后 AA、BB…（重复同一个字母）
        text = chr(ord("A") + (n - 1) % 26) * ((n - 1) // 26 + 1)
        return text if fmt == "upperLetter" else text.lower()
    if fmt in ("chineseCounting", "chineseCountingThousand", "japaneseCounting", "taiwaneseCounting",
               "taiwaneseCountingThousand", "koreanCounting"):
        return _chinese_number(n)
    if fmt in ("chineseLegalSimplified", "japaneseLegal"):
        return _chinese_number(n, legal=True)
    if fmt == "ideographTraditional":
        return _TIANGAN[(n - 1) % 10] if n >= 1 else str(n)
    if fmt == "ideographZodiac":
        return _DIZHI[(n - 1) % 12] if n >= 1 else str(n)
    if fmt in ("ideographDigital", "taiwaneseDigital", "japaneseDigitalTenThousand"):
        return "".join("〇一二三四五六七八九"[int(c)] for c in str(n)) if n >= 0 else str(n)
    if fmt in ("decimalFullWidth", "decimalFullWidth2"):
        return str(n).translate(str.maketrans("0123456789", "０１２３４５６７８９"))
    if fmt == "decimalZero":
        return f"{n:02d}"
    if 1 <= n <= 20:
        if fmt in ("decimalEnclosedCircle", "decimalEnclosedCircleChinese", "ideographEnclosedCircle"):
            return chr(0x2460 + n - 1)  # ①
        if fmt == "decimalEnclosedParen":
            return chr(0x2474 + n - 1)  # ⑴
        if fmt == "decimalEnclosedFullstop":
            return chr(0x2488 + n - 1)  # ⒈
    return str(n)


def manual_clause_no(text: str) -> str | None:
    """不带自动编号的段落：从段首的“第X条”“X.Y”提取 clause_no。"""
    m = _MANUAL_CLAUSE.match(text)
    if not m:
        return None
    return (m.group(1) or m.group(2).rstrip(".．"))[:MAX_CLAUSE_LENGTH]


# 仅允许纯结构性条款/多级编号直接落盘与拼回；夹带企业名、项目名等自由文字的自定义编号
# 必须进入正文参与统一加密、脱敏、预览、复检与还原（P1-02）。
_SAFE_CLAUSE_NO = re.compile(
    r"^(?:"
    r"第[零〇一二三四五六七八九十百千万两\d]{1,6}[条章节款项篇编部][.、．:：]?"
    r"|[（(](?:[零〇一二三四五六七八九十百千万两]{1,5}|[甲乙丙丁戊己庚辛壬癸子丑寅卯辰巳午未申酉戌亥]|\d{1,3}|[A-Za-z]|[IVXLCDMivxlcdm]{1,6})[)）][.、．]?"
    r"|(?:[零〇一二三四五六七八九十百千万两]{1,5}|[甲乙丙丁戊己庚辛壬癸子丑寅卯辰巳午未申酉戌亥]|[IVXLCDMivxlcdm]{1,6})[.、．)）]"
    r"|\d{1,3}(?:[.\-]\d{1,3}){0,5}[.、．)）]?"
    r"|[A-Za-z](?:\.\d{1,3}){0,4}[.、．)）]"
    r"|[\u2460-\u249b][.、．]?"
    r"|(?:附件|附录|附表)[零〇一二三四五六七八九十百千万两\dA-Za-z]{1,4}[.、．:：]?"
    r"|(?:Article|Section|Clause|Part|Chapter|Appendix|Annex|Schedule|Item)\s+"
    r"(?:\d{1,3}(?:\.\d{1,3}){0,4}|[A-Za-z]|[IVXLCDMivxlcdm]{1,6})[.、．:：)）]?"
    r")$",
    re.IGNORECASE,
)


def is_safe_clause_no(clause_no: str | None) -> bool:
    """判断编号是否为不含自由文字的纯结构编号。"""
    if not clause_no:
        return True
    return _SAFE_CLAUSE_NO.fullmatch(clause_no.strip()) is not None


# ---------------------------------------------------------------- 包与 XML


def _parse_xml(raw: bytes) -> etree._Element:
    # 正常的 DOCX 部件不会有 DTD；有就按损坏处理，杜绝实体扩展和外部实体
    if b"<!DOCTYPE" in raw or b"<!ENTITY" in raw:
        raise ParseError(MSG_CORRUPT)
    parser = etree.XMLParser(
        resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False,
        remove_comments=True, remove_pis=True,
    )
    root = etree.fromstring(raw, parser)
    if root.getroottree().docinfo.doctype:  # 非 UTF-8 编码时上面的字节检查可能看不到
        raise ParseError(MSG_CORRUPT)
    return root


def _resolve_target(base_dir: str, target: str) -> str:
    if target.startswith("/"):
        return posixpath.normpath(target[1:])
    return posixpath.normpath(posixpath.join(base_dir, target))


class _Package:
    def __init__(self, data: bytes):
        if data[:8] == _OLE_MAGIC:
            raise ParseError(MSG_ENCRYPTED)
        self.zf = zipfile.ZipFile(BytesIO(data))
        infos = self.zf.infolist()
        # 声明大小取自 ZIP 目录；zipfile 读取时不会超出声明大小，所以总量受此限制
        if len(infos) > MAX_ARCHIVE_ENTRIES or sum(i.file_size for i in infos) > MAX_ARCHIVE_BYTES:
            raise ParseError(MSG_TOO_LARGE)
        # OPC 部件名不区分大小写
        self.members = {i.filename.lower(): i for i in infos}

    def xml(self, name: str | None) -> etree._Element | None:
        if name is None:
            return None
        info = self.members.get(name.lower())
        if info is None:
            return None
        return _parse_xml(self.zf.read(info))

    def rels(self, part: str) -> list[tuple[str, str, str]]:
        """返回部件的关系 [(Id, Type, 目标部件名)]，忽略外部链接。"""
        base_dir, base_name = posixpath.split(part)
        root = self.xml(posixpath.join(base_dir, "_rels", f"{base_name}.rels"))
        if root is None:
            return []
        out = []
        for rel in root.iter(_PKG_REL):
            if rel.get("TargetMode") == "External" or not rel.get("Target"):
                continue
            out.append((rel.get("Id") or "", rel.get("Type") or "", _resolve_target(base_dir, rel.get("Target"))))
        return out

    def main_part(self) -> str:
        for _rid, typ, target in self.rels(""):
            if typ.endswith("/officeDocument"):
                return target
        return "word/document.xml"


class _W:
    """WordprocessingML 的元素名和属性名（按文档实际使用的命名空间生成）。"""

    _NAMES = (
        "abstractNum", "abstractNumId", "basedOn", "body", "br", "cellDel", "cellIns", "commentReference", "cr",
        "customXml", "default", "delText", "document", "drawing", "footerReference", "gridAfter", "gridBefore",
        "gridCol", "gridSpan", "tblGrid", "vMerge",
        "headerReference", "id", "ilvl", "ins", "isLgl", "lvl", "lvlOverride", "lvlRestart", "lvlText", "moveFrom",
        "moveTo", "name", "noBreakHyphen", "num", "numFmt", "numId", "numPr", "numStyleLink", "object",
        "outlineLvl", "p", "pPr", "pStyle", "pict", "ptab", "r", "rPr", "rPrChange", "sdt", "sdtContent", "sectPr",
        "sectPrChange", "start", "startOverride", "style", "styleId", "sym", "font", "char", "t", "tab", "tbl", "tc", "tcPr", "tr",
        "trPr", "txbxContent", "type", "val", "altChunk",
    )

    def __init__(self, ns: str):
        for name in self._NAMES:
            setattr(self, name, f"{{{ns}}}{name}")
        self.del_ = f"{{{ns}}}del"


def _child_val(parent: etree._Element | None, tag: str, attr: str) -> str | None:
    if parent is None:
        return None
    el = parent.find(tag)
    return None if el is None else el.get(attr)


def _int(value: str | None, default: int | None) -> int | None:
    try:
        return int(value) if value is not None else default
    except ValueError:
        return default


def _checkbox(el: etree._Element, w: _W) -> str:
    symbols = _CHECKBOX_SYMBOLS.get(el.get(w.font, "").casefold())
    if not symbols:
        return ""
    try:
        code = int(el.get(w.char, ""), 16)
    except ValueError:
        return ""
    return symbols.get(code - 0xF000 if 0xF000 <= code <= 0xF0FF else code, "")


def _choose(ac: etree._Element) -> etree._Element | None:
    """mc:AlternateContent 只取一个分支（第一个 Choice，没有则 Fallback），避免同一内容计两次。"""
    for tag in (_MC_CHOICE, _MC_FALLBACK):
        for child in ac:
            if child.tag == tag:
                return child
    return None


# ---------------------------------------------------------------- 样式与编号


@dataclass
class _StyleInfo:
    based_on: str | None
    name: str
    num_id: str | None
    ilvl: int | None
    outline: int | None
    rpr: etree._Element | None = None
    ppr: etree._Element | None = None


_HEADING_NAME = re.compile(r"^(heading\s*[1-9]|title|标题(\s*[1-9])?)$", re.IGNORECASE)


class _Styles:
    def __init__(self, root: etree._Element | None, w: _W):
        self.w = w
        self.styles: dict[str, _StyleInfo] = {}
        self.default_para: str | None = None
        if root is None:
            return
        for st in root.iter(w.style):
            sid = st.get(w.styleId)
            if not sid:
                continue
            ppr = st.find(w.pPr)
            num_pr = ppr.find(w.numPr) if ppr is not None else None
            self.styles[sid] = _StyleInfo(
                based_on=_child_val(st, w.basedOn, w.val),
                name=_child_val(st, w.name, w.val) or "",
                num_id=_child_val(num_pr, w.numId, w.val),
                ilvl=_int(_child_val(num_pr, w.ilvl, w.val), None),
                outline=_int(_child_val(ppr, w.outlineLvl, w.val), None),
                rpr=st.find(w.rPr), ppr=ppr,
            )
            if st.get(w.type) == "paragraph" and st.get(w.default) in ("1", "true", "on"):
                self.default_para = sid

    def chain(self, sid: str | None) -> list[_StyleInfo]:
        out, seen = [], set()
        while sid and sid not in seen and len(out) < 20:
            seen.add(sid)
            info = self.styles.get(sid)
            if info is None:
                break
            out.append(info)
            sid = info.based_on
        return out

    def para_style(self, ppr: etree._Element | None) -> str | None:
        return _child_val(ppr, self.w.pStyle, self.w.val) or self.default_para

    def num_pr(self, sid: str | None) -> tuple[str | None, int | None]:
        num_id = ilvl = None
        for info in self.chain(sid):
            if num_id is None:
                num_id = info.num_id
            if ilvl is None:
                ilvl = info.ilvl
        return num_id, ilvl

    def is_heading(self, ppr: etree._Element | None) -> bool:
        outline = _int(_child_val(ppr, self.w.outlineLvl, self.w.val), None)
        chain = self.chain(self.para_style(ppr))
        if outline is None:
            outline = next((s.outline for s in chain if s.outline is not None), None)
        if outline is not None:
            return 0 <= outline <= 8
        return any(_HEADING_NAME.match(s.name.strip()) for s in chain)


@dataclass
class _Level:
    start: int = 1
    fmt: str = "decimal"
    text: str | None = None
    restart: int | None = None  # lvlRestart：None 为默认（上级出现即重新计数），0 为从不重新计数
    is_lgl: bool = False
    pstyle: str | None = None


@dataclass
class _Num:
    abstract_id: str
    starts: dict[int, int]
    levels: dict[int, _Level]


class _Numbering:
    """按 numId、ilvl 和 lvlText 计算自动编号文字（SPEC 8.3）。

    计数器：没有 lvlOverride 的 num 共用其 abstractNum 的计数器（Word 中同一列表的延续）；
    有 lvlOverride（startOverride 或重定义级别）的 num 单独计数。
    """

    def __init__(self, root: etree._Element | None, w: _W, styles: _Styles):
        self.w = w
        self.styles = styles
        self.abstracts: dict[str, tuple[dict[int, _Level], str | None]] = {}
        self.nums: dict[str, _Num] = {}
        self.counters: dict[tuple[str, str], dict[int, int]] = {}
        self._levels_cache: dict[str, dict[int, _Level]] = {}
        if root is None:
            return
        for ab in root.iter(w.abstractNum):
            aid = ab.get(w.abstractNumId)
            if aid is not None:
                levels = {}
                for lvl in ab.findall(w.lvl):
                    ilvl = _int(lvl.get(w.ilvl), None)
                    if ilvl is not None and 0 <= ilvl <= 8:
                        levels[ilvl] = self._level(lvl)
                self.abstracts[aid] = (levels, _child_val(ab, w.numStyleLink, w.val))
        for num in root.iter(w.num):
            num_id = num.get(w.numId)
            aid = _child_val(num, w.abstractNumId, w.val)
            if num_id is None or aid is None:
                continue
            starts: dict[int, int] = {}
            levels: dict[int, _Level] = {}
            for ov in num.findall(w.lvlOverride):
                ilvl = _int(ov.get(w.ilvl), None)
                if ilvl is None or not 0 <= ilvl <= 8:
                    continue
                start = _int(_child_val(ov, w.startOverride, w.val), None)
                if start is not None:
                    starts[ilvl] = start
                lvl = ov.find(w.lvl)
                if lvl is not None:
                    levels[ilvl] = self._level(lvl)
            self.nums[num_id] = _Num(aid, starts, levels)

    def _level(self, lvl: etree._Element) -> _Level:
        w = self.w
        is_lgl = lvl.find(w.isLgl)
        return _Level(
            start=_int(_child_val(lvl, w.start, w.val), 1),
            fmt=_child_val(lvl, w.numFmt, w.val) or "decimal",
            text=_child_val(lvl, w.lvlText, w.val),
            restart=_int(_child_val(lvl, w.lvlRestart, w.val), None),
            is_lgl=is_lgl is not None and is_lgl.get(w.val) not in ("0", "false", "off"),
            pstyle=_child_val(lvl, w.pStyle, w.val),
        )

    def _abstract_levels(self, aid: str, depth: int = 0) -> dict[int, _Level]:
        levels, style_link = self.abstracts.get(aid, ({}, None))
        if levels or not style_link or depth > 5:
            return levels
        # numStyleLink：级别定义在该编号样式所指向的 num 上
        num_id, _ = self.styles.num_pr(style_link)
        target = self.nums.get(num_id) if num_id else None
        if target is None or target.abstract_id == aid:
            return levels
        return self._abstract_levels(target.abstract_id, depth + 1)

    def levels(self, num_id: str) -> dict[int, _Level]:
        if num_id not in self._levels_cache:
            num = self.nums.get(num_id)
            levels: dict[int, _Level] = {}
            if num is not None:
                levels = dict(self._abstract_levels(num.abstract_id))
                levels.update(num.levels)
                for ilvl, start in num.starts.items():
                    if ilvl in levels:
                        levels[ilvl] = replace(levels[ilvl], start=start)
            self._levels_cache[num_id] = levels
        return self._levels_cache[num_id]

    def lookup(self, ppr: etree._Element | None) -> tuple[str, int] | None:
        """段落的 (numId, ilvl)：段落直接设置优先，其次段落样式（含 basedOn 链）；numId=0 表示取消编号。"""
        w = self.w
        num_pr = ppr.find(w.numPr) if ppr is not None else None
        sid = self.styles.para_style(ppr)
        style_num, style_ilvl = self.styles.num_pr(sid)
        num_id = _child_val(num_pr, w.numId, w.val) or style_num
        if num_id is None or _int(num_id, 0) == 0:
            return None
        levels = self.levels(num_id)
        if not levels:
            return None
        ilvl = _int(_child_val(num_pr, w.ilvl, w.val), None)
        if ilvl is None:
            ilvl = style_ilvl
        if ilvl is None:
            ilvl = next((i for i, lv in sorted(levels.items()) if sid and lv.pstyle == sid), 0)
        return (num_id, ilvl) if ilvl in levels else None

    def advance(self, num_id: str, ilvl: int) -> str | None:
        """计数并返回编号文字；项目符号或没有编号文字时返回 None。"""
        levels = self.levels(num_id)
        num = self.nums[num_id]
        key = ("num", num_id) if (num.starts or num.levels) else ("abstract", num.abstract_id)
        counter = self.counters.setdefault(key, {})
        lvl = levels[ilvl]
        counter[ilvl] = counter[ilvl] + 1 if ilvl in counter else lvl.start
        for deeper in [d for d in counter if d > ilvl]:
            restart = levels[deeper].restart if deeper in levels else None
            if restart is None or (restart > 0 and ilvl < restart):
                del counter[deeper]
        if lvl.fmt == "bullet" or not lvl.text:
            return None

        def render(m: re.Match) -> str:
            k = int(m.group(1)) - 1
            ref = levels.get(k)
            if ref is None:
                return ""
            fmt = "decimal" if lvl.is_lgl and ref.fmt != "none" else ref.fmt
            return format_number(fmt, counter.get(k, ref.start))

        text = _LVL_PLACEHOLDER.sub(render, lvl.text).strip()
        return text[:MAX_CLAUSE_LENGTH] or None


# ---------------------------------------------------------------- 解析


@dataclass
class _Inline:
    parts: list[str] = field(default_factory=list)
    length: int = 0
    rev: bool = False
    hidden_spans: list[list[int]] = field(default_factory=list)
    visibility_revisions: list[list[int]] = field(default_factory=list)
    side: list[tuple] = field(default_factory=list)
    before: list[str] = field(default_factory=list)  # 拒绝全部修订后的文字（V35-D-02）
    ins: int = 0  # 正处在 w:ins / w:moveTo 之内的层数


@dataclass
class _Para:
    text: str
    rev: bool
    mark_deleted: bool
    side: list[tuple]
    numbered: bool = False
    clause: str | None = None
    heading: bool = False
    paragraphs: list[etree._Element] = field(default_factory=list)
    hidden_spans: list[list[int]] = field(default_factory=list)
    visibility_revisions: list[list[int]] = field(default_factory=list)
    before: str = ""


@dataclass
class TrackedDocx(ParsedFile):
    """仅 track=True 返回的内存追踪信息；None 表示非正文，不进入库中节点。"""

    document: etree._Element | None = None
    node_paragraphs: dict[str, list[etree._Element] | None] = field(default_factory=dict)


@dataclass
class ComparisonDocx(ParsedFile):
    omitted: list[str] = field(default_factory=list)


@dataclass
class _ComparisonNode(ParsedNode):
    visibility_revisions: list[list[int]] = field(default_factory=list)

    def __post_init__(self) -> None:
        if self.visibility_revisions:
            offsets = [0]
            for char in self.text:
                offsets.append(offsets[-1] + len(strip_invisible(char)))
            self.visibility_revisions = [[offsets[a], offsets[b]] for a, b in self.visibility_revisions
                                         if offsets[a] < offsets[b]]
        super().__post_init__()


_FlatParagraph = tuple[str, bool, list, str, list]


class _DocxParser:
    def __init__(self, data: bytes, file_seq: int, *, track: bool = False, preserve_whitespace: bool = False):
        self.pkg = _Package(data)
        self.f = f"F{file_seq}"
        self.has_revisions = False
        self.embedded_objects: set[etree._Element] = set()
        self.p = 0  # 正文段落序号
        self.t = 0  # 正文顶层表格序号
        self.grid = DocxGrid()
        self.comments: dict[str, etree._Element] = {}
        self.emitted_comments: set[str] = set()
        self.track = track
        self.preserve_whitespace = preserve_whitespace
        self.node_paragraphs: dict[str, list[etree._Element] | None] = {}
        self.missing_images = 0
        self.other_images: set[etree._Element] = set()
        self.in_body = False  # 当前是否在主文档正文块内（修订保留逻辑使用）
        self.current_part = "body"  # 当前解析区域：body / header / footer / comment / textbox
        self.current_image_targets: dict[str, str] = {}
        self.comment_image_targets: dict[str, str] = {}
        self.placeholders: dict[int, tuple[str | None, str, bool, etree._Element | None, ParsedNode | None]] = {}
        self.pending_before = ""  # 接受修订后没有出节点、拒绝后有文字的内容，并入下一个正文节点（V35-D-02）

    # -- 总流程

    def parse(self) -> ParsedFile:
        doc_part = self.pkg.main_part()
        root = self.pkg.xml(doc_part)
        if root is None:
            raise ParseError(MSG_CORRUPT)
        ns = etree.QName(root).namespace
        if ns not in _W_NAMESPACES or etree.QName(root).localname != "document":
            raise ParseError(MSG_CORRUPT)
        w = self.w = _W(ns)
        body = root.find(w.body)
        if body is None:
            raise ParseError(MSG_CORRUPT)

        rels = self.pkg.rels(doc_part)
        by_id = {rid: target for rid, _typ, target in rels}

        def first(kind: str) -> str | None:
            return next((target for _rid, typ, target in rels if typ.endswith("/" + kind)), None)

        self.styles = _Styles(self.pkg.xml(first("styles")), w)
        self.theme_colors = {}
        theme = self.pkg.xml(first("theme"))
        if theme is not None:
            for scheme in theme.iter():
                if isinstance(scheme.tag, str) and etree.QName(scheme).localname == 'clrScheme':
                    for color in scheme:
                        if len(color):
                            self.theme_colors[etree.QName(color).localname] = (
                                color[0].get('lastClr') or color[0].get('val') or '').upper()
        self.numbering = _Numbering(self.pkg.xml(first("numbering")), w, self.styles)
        comments_part = first("comments")
        comments_root = self.pkg.xml(comments_part)
        if comments_part:
            self.comment_image_targets = {
                rid: target for rid, typ, target in self.pkg.rels(comments_part) if typ.endswith(_IMAGE_REL)
            }
        if comments_root is not None:
            for c in comments_root.iter(f"{{{ns}}}comment"):
                cid = c.get(w.id)
                if cid is not None and cid not in self.comments:
                    self.comments[cid] = c

        headers, footers = self._header_footer_parts(body, by_id)
        nodes: list[ParsedNode] = []
        for parts, part, prefix in ((headers, "header", "H"), (footers, "footer", "FT")):
            n = 0
            for name in parts:
                story = self.pkg.xml(name)
                if story is None:
                    continue
                self.current_part = part
                self.current_image_targets = {
                    rid: target for rid, typ, target in self.pkg.rels(name) if typ.endswith(_IMAGE_REL)
                }
                items, side = self._flatten(story)
                last_loc = None
                for text, rev, hidden, before, visibility in items:
                    n += 1
                    last_loc = f"{self.f}-{prefix}{n}"
                    nodes.append(self._node(last_loc, "paragraph", part, text, rev=rev,
                                            hidden=hidden, before=before if before != text else None,
                                            visibility=visibility))
                nodes.extend(self._side_nodes(side, last_loc))
        self.in_body = True
        self.current_part = "body"
        self.current_image_targets = {rid: target for rid, typ, target in rels if typ.endswith(_IMAGE_REL)}
        nodes.extend(self._body(body))
        if self.preserve_whitespace and self.pending_before:
            nodes.append(ParsedNode(f"{self.f}-P{self.p + 1}", 0, "paragraph", "body", "",
                                    has_revision=True, text_before=self.pending_before))
        self.in_body = False
        leftover = [("cm", cid) for cid in self.comments if cid not in self.emitted_comments]
        nodes.extend(self._side_nodes(leftover, None))

        notes = [label for kind, label in (("footnotes", "脚注"), ("endnotes", "尾注"))
                 if self._has_note_text(self.pkg.xml(first(kind)))]
        nodes, images, img_owners = self._images(nodes)
        self._finalize(nodes)
        for img, owner_node in zip(images, img_owners):
            if owner_node is not None and owner_node.loc:
                img.parent_loc = owner_node.loc
        warnings = self._warnings(nodes, bool(notes))
        if self.track:
            return TrackedDocx(nodes=nodes, page_count=None, has_revisions=self.has_revisions,
                               warnings=warnings, document=root, docx_grid=self.grid,
                               node_paragraphs=self.node_paragraphs, images=images)
        if self.preserve_whitespace:
            omitted = notes + (["批注"] if self.comments else [])
            if images or self.missing_images or self.other_images:
                omitted.append("图片")
            if self.embedded_objects:
                omitted.append("嵌入对象")
            return ComparisonDocx(nodes=nodes, page_count=None, has_revisions=self.has_revisions,
                                  warnings=warnings, images=images, omitted=omitted, docx_grid=self.grid)
        return ParsedFile(nodes=nodes, page_count=None, has_revisions=self.has_revisions,
                          warnings=warnings, images=images, docx_grid=self.grid)

    def _images(self, nodes: list[ParsedNode]) -> tuple[list[ParsedNode], list[DocxImage], list[ParsedNode | None]]:
        """取出图片占位节点并执行“正文优先”的去重（PRD-B04）：
        - 同媒体路径（小写）若同时出现在正文与非正文区域，优先保留首次正文出现，合格正文只出现一次；
        - 仅在非正文区域出现的同媒体路径按首次出现保留一条（标记其真实 part，绝不归为 body）；
        - 关系缺失或压缩包无此文件的记录 missing=True 并计入 missing_images（兼容 WARN_EMBEDDED）。
        """
        out: list[ParsedNode] = []
        images: list[DocxImage] = []
        owners: list[ParsedNode | None] = []
        seen_idx: dict[str, int] = {}
        for node in nodes:
            if node.kind != "image":
                out.append(node)
                continue
            target, part, floating, paragraph, owner_node = self.placeholders[id(node)]
            if target is None or target.lower() not in self.pkg.members:
                self.missing_images += 1
                images.append(DocxImage(
                    target="", after=len(out), parent_loc=node.parent_loc,
                    paragraph=paragraph, part=part, floating=floating, missing=True,
                ))
                owners.append(owner_node)
                continue
            key = target.lower()
            entry = DocxImage(
                target=target, after=len(out), parent_loc=node.parent_loc,
                paragraph=paragraph, part=part, floating=floating, missing=False,
            )
            if key not in seen_idx:
                seen_idx[key] = len(images)
                images.append(entry)
                owners.append(owner_node)
            else:
                prev_i = seen_idx[key]
                # 若此前仅在排除区域见过该图，而本次出现在正文，则升级为正文图（正文优先，且只出现一次）。
                if images[prev_i].part != "body" and part == "body":
                    images[prev_i] = entry
                    owners[prev_i] = owner_node
        return out, images, owners

    def _header_footer_parts(self, body: etree._Element, by_id: dict[str, str]) -> tuple[list[str], list[str]]:
        """按各节 sectPr 中引用的顺序取页眉、页脚部件（去重）。"""
        w = self.w
        headers: list[str] = []
        footers: list[str] = []
        for sect in body.iter(w.sectPr):
            parent = sect.getparent()
            if parent is not None and parent.tag == w.sectPrChange:  # 修订前的旧节属性
                continue
            for ref in sect:
                target_list = headers if ref.tag == w.headerReference else footers if ref.tag == w.footerReference else None
                if target_list is None:
                    continue
                rid = next((ref.get(a) for a in _REL_ID_ATTRS if ref.get(a)), None)
                target = by_id.get(rid) if rid else None
                if target and target not in target_list:
                    target_list.append(target)
        return headers, footers

    def _has_note_text(self, root: etree._Element | None) -> bool:
        if root is None:
            return False
        for note in root:
            if not isinstance(note.tag, str) or etree.QName(note).localname not in ("footnote", "endnote"):
                continue
            if note.get(self.w.type) in ("separator", "continuationSeparator", "continuationNotice"):
                continue
            items, _side = self._flatten(note)
            if items:
                return True
        return False

    def _finalize(self, nodes: list[ParsedNode]) -> None:
        tb = cm = 0
        for i, node in enumerate(nodes, start=1):
            node.ord = i
            if node.part == "textbox":
                tb += 1
                node.loc = f"{self.f}-TB{tb}"
            elif node.part == "comment":
                cm += 1
                node.loc = f"{self.f}-CM{cm}"
            if len(node.loc) > MAX_LOC_LENGTH:
                raise ParseError(MSG_CORRUPT)
            if self.track and node.part != "body":
                self.node_paragraphs[node.loc] = None

    def _warnings(self, nodes: list[ParsedNode], notes: bool) -> list[str]:
        parts = {n.part for n in nodes}
        warnings = []
        if self.has_revisions:
            warnings.append(WARN_REVISIONS)
        if parts & {"header", "footer"}:
            warnings.append(WARN_HEADER_FOOTER)
        if "comment" in parts:
            warnings.append(WARN_COMMENTS)
        if "textbox" in parts:
            warnings.append(WARN_TEXTBOXES)
        if notes:
            warnings.append(WARN_NOTES)
        embedded = len(self.embedded_objects) + len(self.other_images) + self.missing_images
        if embedded:
            warnings.append(WARN_EMBEDDED.format(count=embedded))
        if "body" not in parts:
            warnings.append(WARN_EMPTY)
        return warnings

    # -- 节点

    def _node(self, loc: str, kind: str, part: str, text: str, *, clause: str | None = None,
              parent: str | None = None, rev: bool = False, before: str | None = None,
              hidden: list | None = None, visibility: list | None = None) -> ParsedNode:
        if visibility:
            return _ComparisonNode(loc, 0, kind, part, text, clause_no=clause, parent_loc=parent,
                                   has_revision=rev, hidden_spans=hidden or None, text_before=before,
                                   visibility_revisions=visibility)
        return ParsedNode(loc=loc, ord=0, kind=kind, part=part, text=text, clause_no=clause,
                          parent_loc=parent, has_revision=rev, hidden_spans=hidden or None, text_before=before)

    def _side_nodes(self, items: list[tuple], parent: str | None, *, owner_node: ParsedNode | None = None) -> list[ParsedNode]:
        """文本框、批注和图片占位节点；loc 在 _finalize 中按最终顺序编号。"""
        out = []
        for item in items:
            if item[0] == "img":
                _, target, part, floating, paragraph = item
                node = self._node("", "image", part, "", parent=parent)
                self.placeholders[id(node)] = (target, part, floating, paragraph, owner_node)
                out.append(node)
                continue
            if item[0] == "tb":
                _, text, rev, hidden, before, visibility, tb_side = item
                tb_node = None
                if text or before:
                    tb_node = self._node("", "paragraph", "textbox", text, parent=parent, rev=rev,
                                         hidden=hidden, before=before, visibility=visibility)
                    out.append(tb_node)
                if tb_side:
                    out.extend(self._side_nodes(tb_side, parent, owner_node=tb_node or owner_node))
                continue
            cid = item[1]
            if cid in self.emitted_comments or cid not in self.comments:
                continue
            self.emitted_comments.add(cid)
            prev_part = self.current_part
            prev_targets = self.current_image_targets
            self.current_part = "comment"
            self.current_image_targets = self.comment_image_targets
            try:
                texts, side = self._flatten(self.comments[cid])
            finally:
                self.current_part = prev_part
                self.current_image_targets = prev_targets
            cm_node = None
            if texts:
                cm_node = self._node("", "paragraph", "comment", "\n".join(t for t, _, _, _, _ in texts), parent=parent,
                                     rev=any(r for _, r, _, _, _ in texts))
                out.append(cm_node)
            out.extend(self._side_nodes(side, parent, owner_node=cm_node or owner_node))
        return out

    # -- 块级遍历

    def _items(self, el: etree._Element, want: tuple[str, ...]):
        """el 的子元素中 tag 属于 want 的，穿过内容控件、自定义 XML 和 AlternateContent 包装。"""
        w = self.w
        for child in el:
            tag = child.tag
            if tag in want:
                yield child
            elif tag == w.sdt:
                content = child.find(w.sdtContent)
                if content is not None:
                    yield from self._items(content, want)
            elif tag == w.customXml:
                yield from self._items(child, want)
            elif tag == _MC_AC:
                branch = _choose(child)
                if branch is not None:
                    yield from self._items(branch, want)
            elif tag == w.altChunk:  # 嵌入的外部文档（HTML、RTF 等），不解析
                self.embedded_objects.add(child)

    def _rows(self, tbl: etree._Element):
        """表格中接受修订后仍存在的行：(tr, 整行是插入的)。"""
        w = self.w
        for tr in self._items(tbl, (w.tr,)):
            tr_pr = tr.find(w.trPr)
            if tr_pr is not None and tr_pr.find(w.del_) is not None:
                self.has_revisions = True
                if self.in_body:  # 整行删除且留痕：拒绝修订后这一行还在，文字并入下一个正文节点
                    self._pend("".join(e.text or "" for e in tr.iter(w.t, w.delText)).strip())
                continue
            inserted = tr_pr is not None and tr_pr.find(w.ins) is not None
            if inserted:
                self.has_revisions = True
            yield tr, inserted

    def _cells(self, tr: etree._Element, grid_before: int):
        """行中接受修订后仍存在的单元格：(tc, 所在网格列, 横跨, 有修订)。"""
        w = self.w
        col = 1 + grid_before
        for tc in self._items(tr, (w.tc,)):
            tc_pr = tc.find(w.tcPr)
            span = max(1, _int(_child_val(tc_pr, w.gridSpan, w.val), 1))
            if tc_pr is not None and tc_pr.find(w.cellDel) is not None:
                self.has_revisions = True
                continue
            inserted = tc_pr is not None and tc_pr.find(w.cellIns) is not None
            if inserted:
                self.has_revisions = True
            yield tc, col, span, inserted
            col += span

    @staticmethod
    def _absorb(carry: _Para | None, para: _Para) -> _Para:
        """段落标记被删除的段落（carry）并入下一段。"""
        if carry is None:
            return para
        para.hidden_spans = carry.hidden_spans + [[a + len(carry.text), b + len(carry.text)]
                                                  for a, b in para.hidden_spans]
        para.visibility_revisions = carry.visibility_revisions + [[a + len(carry.text), b + len(carry.text)]
                                                                 for a, b in para.visibility_revisions]
        para.text = carry.text + para.text
        para.before = carry.before + para.before
        para.rev = True
        para.side = carry.side + para.side
        para.paragraphs = carry.paragraphs + para.paragraphs
        return para

    def _body(self, body: etree._Element) -> list[ParsedNode]:
        w = self.w
        out: list[ParsedNode] = []
        carry: _Para | None = None
        for blk in self._items(body, (w.p, w.tbl)):
            if blk.tag == w.p:
                para = self._absorb(carry, self._paragraph(blk, body=True))
                carry = None
                if para.mark_deleted:
                    carry = para
                    continue
                self._emit_paragraph(para, out)
            else:
                if carry is not None:
                    self._emit_paragraph(carry, out)
                    carry = None
                self.t += 1
                self._table(blk, f"{self.f}-T{self.t}", None, out)
        if carry is not None:
            self._emit_paragraph(carry, out)
        return out

    def _pend(self, before: str) -> None:
        self.pending_before = "\n".join(t for t in (self.pending_before, before) if t)

    def _spaced_before(self, text: str) -> str:
        return text if self.preserve_whitespace and text.strip() else text.strip()

    def _before(self, text: str, before: str) -> str | None:
        """拒绝修订后的文字：并入此前没出节点的删除内容；与接受后相同时为 None。"""
        before, self.pending_before = "\n".join(t for t in (self.pending_before, before) if t), ""
        return before if before != text else None

    def _visible_text(self, para: _Para) -> str:
        stripped = para.text.strip()
        return para.text if self.preserve_whitespace and stripped else stripped

    def _emit_paragraph(self, para: _Para, out: list[ParsedNode]) -> None:
        text = self._visible_text(para)
        loc = None
        if not text and para.before.strip():
            self._pend(self._spaced_before(para.before))
        if text:
            self.p += 1
            loc = f"{self.f}-P{self.p}"
            kind = "heading" if para.heading else "list_item" if para.numbered else "paragraph"
            hidden = self._trim_hidden(para)
            visibility = para.visibility_revisions
            before_raw = self._spaced_before(para.before)
            clause = para.clause
            if clause and not is_safe_clause_no(clause):
                # 含自由文字的自定义自动编号并入正文，随正文一起加密、脱敏、复检与还原，
                # 避免明文落盘 doc_nodes.clause_no 或外发时重复拼接（P1-02）。
                if not text.startswith(clause):
                    prefix = f"{clause} "
                    shift = len(prefix)
                    text = prefix + text
                    if hidden:
                        hidden = [[s + shift, e + shift] for s, e in hidden]
                    if visibility:
                        visibility = [[s + shift, e + shift] for s, e in visibility]
                    if before_raw and not before_raw.startswith(clause):
                        before_raw = prefix + before_raw
                clause = None
            else:
                clause = clause or manual_clause_no(text)
            out.append(self._node(loc, kind, "body", text, clause=clause,
                                  rev=para.rev, hidden=hidden, visibility=visibility,
                                  before=self._before(text, before_raw)))
            if self.track:
                self.node_paragraphs[loc] = para.paragraphs
        out.extend(self._side_nodes(para.side, loc))

    def _table(self, tbl: etree._Element, prefix: str, parent: str | None, out: list[ParsedNode]) -> None:
        w = self.w
        table = DocxGridTable(prefix, parent, len(tbl.findall(f"{w.tblGrid}/{w.gridCol}")))
        self.grid.tables.append(table)
        previous_merges: dict[tuple[int, int], DocxGridCell] = {}
        for r, (tr, row_inserted) in enumerate(self._rows(tbl), 1):
            tr_pr = tr.find(w.trPr)
            before = max(0, _int(_child_val(tr_pr, w.gridBefore, w.val), 0))
            after = max(0, _int(_child_val(tr_pr, w.gridAfter, w.val), 0))
            row = DocxGridRow(r, before, after)
            table.rows.append(row)
            end = before
            merges: dict[tuple[int, int], DocxGridCell] = {}
            for tc, col, span, cell_inserted in self._cells(tr, before):
                cell = DocxGridCell(f"{prefix}-R{r}-C{col}", r, col, span)
                row.cells.append(cell)
                end = col + span - 1
                merge = tc.find(f"{w.tcPr}/{w.vMerge}")
                if merge is not None:
                    key = (col, span)
                    mode = merge.get(w.val, "continue")
                    if mode == "restart":
                        merges[key] = cell
                    elif mode == "continue" and (master := previous_merges.get(key)) is not None:
                        master.row_span += 1
                        cell.merge_master_loc = master.loc
                        merges[key] = master
                        continue
                self._cell(tc, cell.loc, parent, out, row_inserted or cell_inserted)
            table.column_count = max(table.column_count, end + after)
            previous_merges = merges

    def _cell(self, tc: etree._Element, loc: str, parent: str | None, out: list[ParsedNode], rev: bool) -> None:
        """单元格的直接段落合成一个节点（多段用换行连接）；嵌套表格单独编号，排在该单元格之后。"""
        w = self.w
        texts: list[str] = []
        side: list[tuple] = []
        nested: list[ParsedNode] = []
        k = 0
        carry: _Para | None = None

        paragraphs: list[etree._Element] = []
        hidden: list[list[int]] = []
        visibility: list[list[int]] = []
        befores: list[str] = []
        inserted = rev  # 整行或整格是插入的：拒绝修订后没有这一格

        def take(para: _Para) -> None:
            nonlocal rev
            if self.track:
                paragraphs.extend(para.paragraphs)
            before = self._spaced_before(para.before)
            if before:
                befores.append(before)
            text = self._visible_text(para)
            if text:
                offset = sum(len(t) + 1 for t in texts)
                hidden.extend([[a + offset, b + offset] for a, b in (self._trim_hidden(para) or [])])
                visibility.extend([[a + offset, b + offset] for a, b in para.visibility_revisions])
                texts.append(text)
            rev = rev or para.rev
            side.extend(para.side)

        for blk in self._items(tc, (w.p, w.tbl)):
            if blk.tag == w.p:
                para = self._absorb(carry, self._paragraph(blk, body=True))
                carry = None
                if para.mark_deleted:
                    carry = para
                    continue
                take(para)
            else:
                if carry is not None:
                    take(carry)
                    carry = None
                k += 1
                prefix = f"{loc}-T{k}"
                if len(prefix) + _ROW_COL_RESERVE > MAX_LOC_LENGTH:
                    # 嵌套过深，loc 会超出字段长度：文字并入本单元格，不丢内容
                    items, sub_side = self._flatten_table(blk)
                    for t, _, spans, before, marks in items:
                        if before:
                            befores.append(before)
                        if not t:
                            continue
                        offset = sum(len(text) + 1 for text in texts)
                        hidden.extend([[a + offset, b + offset] for a, b in spans])
                        visibility.extend([[a + offset, b + offset] for a, b in marks])
                        texts.append(t)
                    rev = rev or any(r for _, r, _, _, _ in items)
                    side.extend(sub_side)
                    if self.track:
                        paragraphs.extend(p for p in blk.iter(w.p)
                                          if not any(a.tag == w.txbxContent for a in p.iterancestors()))
                else:
                    self._table(blk, prefix, loc, nested)
        if carry is not None:
            take(carry)
        text = "\n".join(texts)
        before = "" if inserted else "\n".join(befores)
        if not text and before:
            self._pend(before)
        if text:
            out.append(self._node(loc, "table_cell", "body", text, parent=parent, rev=rev,
                                  hidden=hidden, visibility=visibility, before=self._before(text, before)))
            if self.track:
                self.node_paragraphs[loc] = paragraphs
        out.extend(self._side_nodes(side, loc))
        out.extend(nested)

    def _flatten(self, container: etree._Element) -> tuple[list[_FlatParagraph], list[tuple]]:
        """顺序取出段落（文字、有修订、隐藏区间、拒绝修订后的文字），表格逐格展开。"""
        w = self.w
        items: list[_FlatParagraph] = []
        side: list[tuple] = []
        carry: _Para | None = None

        def take(para: _Para) -> None:
            text = self._visible_text(para)
            before = self._spaced_before(para.before)
            if text or (self.preserve_whitespace and before):
                items.append((text, para.rev, self._trim_hidden(para) or [], before, para.visibility_revisions))
            side.extend(para.side)

        for blk in self._items(container, (w.p, w.tbl)):
            if blk.tag == w.p:
                para = self._absorb(carry, self._paragraph(blk, body=False))
                carry = None
                if para.mark_deleted:
                    carry = para
                    continue
                take(para)
            else:
                if carry is not None:
                    take(carry)
                    carry = None
                sub_items, sub_side = self._flatten_table(blk)
                items.extend(sub_items)
                side.extend(sub_side)
        if carry is not None:
            take(carry)
        return items, side

    def _flatten_table(self, tbl: etree._Element) -> tuple[list[_FlatParagraph], list[tuple]]:
        items: list[_FlatParagraph] = []
        side: list[tuple] = []
        for tr, row_inserted in self._rows(tbl):
            for tc, _col, _span, cell_inserted in self._cells(tr, 0):
                sub_items, sub_side = self._flatten(tc)
                inserted = row_inserted or cell_inserted
                items.extend((t, r or inserted, h, "" if inserted else b, [] if inserted else v)
                             for t, r, h, b, v in sub_items)
                side.extend(sub_side)
        return items, side

    # -- 段落与行内

    def _paragraph(self, p: etree._Element, *, body: bool) -> _Para:
        """接受修订后的段落文字。body=True 时计算自动编号（推进计数器）和标题判断。"""
        w = self.w
        ppr = p.find(w.pPr)
        mark_rpr = ppr.find(w.rPr) if ppr is not None else None
        mark_deleted = mark_rpr is not None and (
            mark_rpr.find(w.del_) is not None or mark_rpr.find(w.moveFrom) is not None)
        mark_inserted = mark_rpr is not None and (
            mark_rpr.find(w.ins) is not None or mark_rpr.find(w.moveTo) is not None)
        ctx = _Inline()
        self._inline(p, ctx)
        para = _Para(text="".join(ctx.parts), rev=ctx.rev or mark_deleted or mark_inserted,
                     mark_deleted=mark_deleted, side=ctx.side, hidden_spans=ctx.hidden_spans,
                     visibility_revisions=ctx.visibility_revisions, before="".join(ctx.before))
        if self.track and body:
            para.paragraphs = [p]
        if para.rev:
            self.has_revisions = True
        if body and not mark_deleted:
            num = self.numbering.lookup(ppr)
            if num is not None:
                para.numbered = True
                para.clause = self.numbering.advance(*num)
            para.heading = self.styles.is_heading(ppr)
        return para

    def _inline(self, el: etree._Element, ctx: _Inline) -> None:
        w = self.w
        for child in el:
            tag = child.tag
            if not isinstance(tag, str) or tag in (w.pPr, w.rPr):
                continue
            if tag == w.r:
                self._run(child, ctx)
            elif tag in (w.del_, w.moveFrom):  # 删除和移走的内容不计入，只记入拒绝修订后的文字
                ctx.rev = True
                self._deleted(child, ctx)
            elif tag in (w.ins, w.moveTo):
                ctx.rev = True
                ctx.ins += 1
                self._inline(child, ctx)
                ctx.ins -= 1
            elif tag == _MC_AC:
                branch = _choose(child)
                if branch is not None:
                    self._inline(branch, ctx)
            elif tag == w.sdt:
                content = child.find(w.sdtContent)
                if content is not None:
                    self._inline(content, ctx)
            elif tag == w.txbxContent:
                self._textbox(child, ctx)
            elif tag in _MATH_T:
                ctx.parts.append(child.text or "")
                ctx.length += len(child.text or "")
                if not ctx.ins:
                    ctx.before.append(child.text or "")
            else:  # 超链接、智能标记、简单域、自定义 XML、公式等容器
                self._inline(child, ctx)

    def _deleted(self, el: etree._Element, ctx: _Inline) -> None:
        """w:del / w:moveFrom 中的文字（拒绝修订后的视图），文本框除外。"""
        w = self.w
        for e in el.iter():
            if any(a.tag == w.txbxContent for a in e.iterancestors()):
                continue
            if e.tag in (w.t, w.delText):
                ctx.before.append(e.text or "")
            elif e.tag == w.sym:
                ctx.before.append(_checkbox(e, w))
            elif e.tag in (w.tab, w.ptab):
                ctx.before.append("\t")
            elif e.tag in (w.br, w.cr):
                ctx.before.append("\n")

    def _run(self, r: etree._Element, ctx: _Inline) -> None:
        w = self.w
        start, part_start = ctx.length, len(ctx.parts)
        for c in r:
            tag = c.tag
            if tag == w.t:
                ctx.parts.append(c.text or "")
            elif tag == w.sym:
                ctx.parts.append(_checkbox(c, w))
            elif tag in (w.tab, w.ptab):
                ctx.parts.append("\t")
            elif tag in (w.br, w.cr):
                ctx.parts.append("\n")
            elif tag == w.noBreakHyphen:
                ctx.parts.append("-")
            elif tag == w.commentReference:
                cid = c.get(w.id)
                if cid is not None:
                    ctx.side.append(("cm", cid))
            elif tag in (w.drawing, w.pict, w.object, _MC_AC):
                self._embedded(c, ctx)
            # 其余（delText、instrText 域代码、softHyphen、脚注引用等）不计入
        if not ctx.ins:
            ctx.before.extend(ctx.parts[part_start:])
        end = ctx.length = start + sum(map(len, ctx.parts[part_start:]))
        if end <= start:
            return
        hidden = self._hidden_run(r)
        if hidden:
            if ctx.hidden_spans and ctx.hidden_spans[-1][1] == start:
                ctx.hidden_spans[-1][1] = end
            else:
                ctx.hidden_spans.append([start, end])
        if self.preserve_whitespace and not ctx.ins:
            props = r.find(w.rPr)
            change = props.find(w.rPrChange) if props is not None else None
            if change is not None:
                ctx.rev = True
                if hidden != self._hidden_run(r, before=change):
                    ctx.visibility_revisions.append([start, end])

    def _trim_hidden(self, para: _Para) -> list[list[int]] | None:
        if self.preserve_whitespace:
            return para.hidden_spans or None
        left = len(para.text) - len(para.text.lstrip())
        right = len(para.text.rstrip())
        spans = [[max(a, left) - left, min(b, right) - left] for a, b in para.hidden_spans
                 if max(a, left) < min(b, right)]
        return spans or None

    def _hidden_run(self, r: etree._Element, *, before: etree._Element | None = None) -> bool:
        w = self.w
        q = lambda name: f'{{{etree.QName(r).namespace}}}{name}'
        p = next((a for a in r.iterancestors() if a.tag == w.p), None)
        ppr = p.find(w.pPr) if p is not None else None
        direct = r.find(w.rPr) if before is None else before.find(w.rPr)
        char = self.styles.chain(_child_val(direct, q('rStyle'), w.val))
        paragraph = self.styles.chain(self.styles.para_style(ppr))
        props = [direct, *(s.rpr for s in char), *(s.rpr for s in paragraph)]

        def effective(name):
            return next((el for pr in props if pr is not None
                         and (el := pr.find(q(name))) is not None), None)

        vanish, size, color = (effective(k) for k in ('vanish', 'sz', 'color'))
        if vanish is not None and (vanish.get(w.val) or 'true').lower() not in ('0', 'false', 'off'):
            return True
        if size is not None and 0 < _int(size.get(w.val), 0) <= 4:
            return True
        if color is None:
            return False
        theme = color.get(q('themeColor'))
        names = {'background1': 'lt1', 'background2': 'lt2', 'text1': 'dk1', 'text2': 'dk2',
                 'light1': 'lt1', 'light2': 'lt2', 'dark1': 'dk1', 'dark2': 'dk2'}
        value = self.theme_colors.get(names.get(theme, theme)) if theme else color.get(w.val, '').upper()
        # 主题有明暗变换时只认能明确得到白色的情况。
        shade = color.get(q('themeShade'))
        tint = color.get(q('themeTint'))
        white = value == 'FFFFFF' and (not shade or shade.upper() == 'FF')
        if value and tint and tint.upper() == 'FF':
            white = True
        if not white:
            return False
        backgrounds = [*props, ppr, *(s.ppr for s in paragraph)]
        return not any(pr is not None and any(pr.find(q(k)) is not None for k in ('shd', 'highlight'))
                       for pr in backgrounds)

    def _embedded(self, el: etree._Element, ctx: _Inline, *, object_preview: bool = False) -> None:
        """图形、VML、OLE 对象：只取其中的文本框；遇到图片或嵌入对象记下以便提示。"""
        tag = el.tag
        if not isinstance(tag, str):
            return
        if tag == _MC_AC:
            branch = _choose(el)
            if branch is not None:
                for c in branch:
                    self._embedded(c, ctx, object_preview=object_preview)
            return
        if tag == self.w.txbxContent:
            self._textbox(el, ctx)
            return
        if tag == self.w.object and any(isinstance(child.tag, str) and etree.QName(child).localname == "OLEObject"
                                       for child in el.iter()):
            # OLE 对象及其预览图合计一项，避免同时把预览图当成另一张图片。
            self.embedded_objects.add(el)
            object_preview = True
        name = etree.QName(el).localname
        rid = next((el.get(a) for a in (*_REL_ID_ATTRS, *_EMBED_ATTRS) if el.get(a)), None)
        if not object_preview and name in ("blip", "imagedata") and rid:
            target = self.current_image_targets.get(rid)
            floating = any(isinstance(a.tag, str) and etree.QName(a.tag).localname == "anchor"
                           for a in el.iterancestors())
            paragraph = (
                next((a for a in el.iterancestors(self.w.p)
                      if not any(b.tag == self.w.txbxContent for b in a.iterancestors())), None)
                if self.current_part == "body" else None
            )
            ctx.side.append(("img", target, self.current_part, floating, paragraph))
        elif not object_preview and name in ("blip", "imagedata"):
            self.other_images.add(el)
        elif not object_preview and name == "OLEObject":
            self.embedded_objects.add(el)
        for c in el:
            self._embedded(c, ctx, object_preview=object_preview)

    def _textbox(self, txbx: etree._Element, ctx: _Inline) -> None:
        prev_part = self.current_part
        self.current_part = "textbox"
        try:
            items, side = self._flatten(txbx)
        finally:
            self.current_part = prev_part
        texts, befores, hidden, visibility = [], [], [], []
        offset = 0
        for text, _, spans, before, marks in items:
            if text:
                hidden.extend([[a + offset, b + offset] for a, b in spans])
                visibility.extend([[a + offset, b + offset] for a, b in marks])
                texts.append(text)
                offset += len(text) + 1
            if before and not ctx.ins:
                befores.append(before)
        text, before = "\n".join(texts), "\n".join(befores)
        ctx.side.append(("tb", text, bool(ctx.ins) or any(r for _, r, _, _, _ in items),
                         hidden, before if before != text else None, visibility if not ctx.ins else [], side))
