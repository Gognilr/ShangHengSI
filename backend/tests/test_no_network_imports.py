"""T-20：除模型网关、法规只读出口与内网发票 OA 五接口外，backend/app 不导入网络库（SPEC 5、23.2）。

出口在网络层另有封堵，这里只做一条简单的源码检查。
"""
import ast
from pathlib import Path

APP_DIR = Path(__file__).resolve().parents[1] / "app"
ALLOWED = {APP_DIR / "llm" / "gateway.py", APP_DIR / "lawsync" / "client.py", APP_DIR / "invoice_oa" / "client.py",
           APP_DIR / "ops" / "agent_client.py"}  # 唯一固定 AF_UNIX；不得连接 TCP
FORBIDDEN = {"httpx", "requests", "urllib.request", "urllib3", "http.client", "aiohttp", "socket"}


def _imports(source: str) -> list[str]:
    names = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            names += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            names += [node.module] + [f"{node.module}.{a.name}" for a in node.names]
    return [n for n in names if any(n == f or n.startswith(f + ".") for f in FORBIDDEN)]


def test_no_network_imports_outside_gateway_and_lawsync():
    violations = {str(p.relative_to(APP_DIR)): hits for p in sorted(APP_DIR.rglob("*.py"))
                  if p not in ALLOWED and (hits := _imports(p.read_text(encoding="utf-8")))}
    assert violations == {}


def test_ops_agent_uses_only_the_fixed_unix_stream_socket():
    source = (APP_DIR / "ops" / "agent_client.py").read_text(encoding="utf-8")
    assert _imports(source) == ["socket"]
    tree = ast.parse(source)
    attrs = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)
             and isinstance(n.value, ast.Name) and n.value.id == "socket"}
    assert attrs == {"socket","AF_UNIX","SOCK_STREAM","SOL_SOCKET","SO_PEERCRED"}
    creators = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and ast.unparse(n.func) == "socket.socket"]
    assert len(creators) == 1
    assert [ast.unparse(v) for v in creators[0].args] == ["socket.AF_UNIX","socket.SOCK_STREAM"]
    assert not creators[0].keywords
    targets = [n for n in ast.walk(tree) if isinstance(n, ast.Assign) and
               any(isinstance(t, ast.Name) and t.id == "SOCKET_PATH" for t in n.targets)]
    assert len(targets) == 1
    assert ast.unparse(targets[0].value) == "Path('/run/aireview-ops/agent.sock')"
