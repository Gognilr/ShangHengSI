"""分段（SPEC 11.5，设计 docs/design/M5.md 第二节）。纯函数，不碰数据库，不写日志。

外发文本超过分段长度时，按条款或标题边界把正文行切成多段；每段都带完整的审核背景、审核要求和主体说明（由 prompt.py 拼接）。
- 长度按字符数计，只计正文行（含行首编号和换行），不计【主体说明】等。
- 首选切分点：每个文件的第一行、标题、一级条款（由调用方给出 boundary_locs）。
- 贪心：从一个切分点到下一个切分点之前为一个单元，能放进当前段就放入，放不下另起一段；
  单元本身超过上限时按行切开；长行保留原行及脱敏行偏移；不拆开放在括号中的代号和结构标注。
"""
import re
from dataclasses import dataclass

MIN_LIMIT = 1000  # 设置值低于此值时按此值，防止误配置把文件切成上千段
DEFAULT_LIMIT = 60000
_LINE_LOC = re.compile(r"^\[([^\]]+)\]")


class BodyLimitError(ValueError):
    """不可拆分的单元已超出正文上限。只带位置编号。"""


@dataclass(frozen=True)
class LineSlice:
    original: str  # 仅组装消息时持有；不入库
    prefix: int
    start: int  # 原始外发行的字符区间（含定位前缀计数）；end 不包含
    end: int


@dataclass(frozen=True)
class OutLine:
    loc: str  # 行首方括号内的位置编号（节点 loc，或报价明细表汇总行的表格位置）
    text: str  # 整行文字（含 “[loc] ” 前缀），与外发文本中的行逐字相同
    boundary: bool  # 是否是首选切分点
    piece: LineSlice | None = None


@dataclass(frozen=True)
class Chunk:
    index: int  # 从 1 开始
    total: int
    lines: list[str]  # 本段的正文行（不含【主体说明】）
    first_loc: str
    last_loc: str
    locs: frozenset[str]  # 本段全部行的位置编号（结果校验只保留本段内的位置）


    pieces: tuple[LineSlice | None, ...] = ()


def effective_limit(value) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError):
        n = DEFAULT_LIMIT
    if n <= 0:
        n = DEFAULT_LIMIT
    return max(MIN_LIMIT, n)


def outbound_lines(body: str, boundary_locs: set[str]) -> list[OutLine]:
    """外发文本正文（不含【主体说明】行）→ 逐行。正文每行都以 “[loc] ” 开头（outbound.node_line）。"""
    out = []
    for line in body.split("\n"):
        if not line:
            continue
        m = _LINE_LOC.match(line)
        loc = m.group(1) if m else ""
        out.append(OutLine(loc, line, loc in boundary_locs))
    return out


def _size(line: OutLine) -> int:
    return len(line.text) + 1  # 含换行


def _bounded_lines(lines, limit):
    for line in lines:
        if _size(line) <= limit:
            yield line
            continue
        prefix = f"[{line.loc}] "
        if not line.loc or not line.text.startswith(prefix) or len(prefix) + 1 >= limit:
            raise BodyLimitError(line.loc)
        # 不拆开代号和系统写入表格的结构标注。过长结构整轮停下，不截字。
        atoms = iter(re.finditer(r"\[[^\[\]\n]*\]|【[^【】\n]*】|&(?:amp|lt|gt|quot|apos);", line.text[len(prefix):]))
        atom = next(atoms, None)
        size = limit - len(prefix) - 1
        body = line.text[len(prefix):]
        start = 0
        while start < len(body):
            end = min(start + size, len(body))
            while atom is not None and atom.end() <= end:
                atom = next(atoms, None)
            if atom is not None and atom.start() < end < atom.end():
                end = atom.start()
            if end <= start:
                raise BodyLimitError(line.loc)
            a, b = len(prefix) + start, len(prefix) + end
            yield OutLine(line.loc, prefix + body[start:end], line.boundary and start == 0,
                          LineSlice(line.text, len(prefix), a, b))
            start = end


def split_chunks(lines: list[OutLine], limit: int) -> list[Chunk]:
    """正文总长不超过 limit 时只有 1 段；没有正文时也返回 1 个空段。"""
    lines = list(_bounded_lines(lines, limit))
    groups: list[list[OutLine]] = []
    if sum(_size(x) for x in lines) <= limit:
        groups = [list(lines)]
    else:
        units: list[list[OutLine]] = []
        for line in lines:
            if line.boundary or not units:
                units.append([])
            units[-1].append(line)
        current: list[OutLine] = []
        size = 0
        for unit in units:
            usize = sum(_size(x) for x in unit)
            if size + usize <= limit:
                current += unit
                size += usize
                continue
            if current:
                groups.append(current)
                current, size = [], 0
            if usize <= limit:
                current, size = list(unit), usize
                continue
            for line in unit:  # 单元过长：按行切开
                if current and size + _size(line) > limit:
                    groups.append(current)
                    current, size = [], 0
                current.append(line)
                size += _size(line)
        if current:
            groups.append(current)
    total = len(groups)
    return [Chunk(index=i, total=total, lines=[x.text for x in g], first_loc=g[0].loc if g else "",
                  last_loc=g[-1].loc if g else "", locs=frozenset(x.loc for x in g),
                  pieces=tuple(x.piece for x in g) if any(x.piece for x in g) else ())
            for i, g in enumerate(groups, start=1)]
