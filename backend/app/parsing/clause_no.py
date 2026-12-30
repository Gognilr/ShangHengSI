"""手动条款编号提取纯函数（零外部依赖，主站与匿名工具箱识别引擎共用）。"""
import re

MAX_CLAUSE_LENGTH = 32  # doc_nodes.clause_no varchar(32)
_NUMERIC_UNIT = r'(?:万(?:元)?|亿(?:元)?|元|美元|欧元|人民币|[%％‰]|天|日|月|年|台|吨|千克|克|公斤|米|件|套|个|小时|秒)'
MULTILEVEL_NUMBER = rf'\d{{1,3}}(?:[.．]\d{{1,3}})+[.．]?(?=\s)(?!\s+{_NUMERIC_UNIT}(?=$|[\s，,。.;；、]))'

# 不带自动编号时从段首提取 clause_no：“第X条”或“X.Y”（可多级，每级 1–3 位数字）。
# 多级编号后必须有空白，避免把金额、期限、比率当成条款号。
_MANUAL_CLAUSE = re.compile(
    rf"^\s*(?:(第[0-9０-９一二三四五六七八九十百千零〇两]+条)|({MULTILEVEL_NUMBER}))"
)


def manual_clause_no(text: str) -> str | None:
    """不带自动编号的段落：从段首的“第X条”“X.Y”提取 clause_no。"""
    m = _MANUAL_CLAUSE.match(text)
    if not m:
        return None
    return (m.group(1) or m.group(2).rstrip(".．"))[:MAX_CLAUSE_LENGTH]
