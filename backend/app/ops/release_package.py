"""离线服务器包预检；绝不提取、导入、运行归档内容。所有错误仅输出固定原因码。"""
import base64
import binascii
import gzip
import hashlib
import json
import platform
import re
import tarfile
import zlib
from dataclasses import dataclass

from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
from cryptography.hazmat.primitives.serialization import load_pem_public_key
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

FORMAT = "shanghengsi-server-release-v1"
MAX_ARCHIVE = 12 << 30
MAX_EXPANDED = 48 << 30
BLOCK = 1 << 20
HEX = r"[0-9a-f]{64}"
V = r"(?:0|[1-9][0-9]{0,5})(?:\.(?:0|[1-9][0-9]{0,5})){2}(?:-rc[1-9][0-9]{0,4})?"
ROOT = re.compile(fr"aireview-({V})(?:-from-({V}))?")
NAMES = {"backend", "web", "db", "converter", "transcriber", "translator"}
CORE = {"backend", "web", "db", "converter"}
CADDY = {"Caddyfile", *("caddy/"+x for x in ("development.global", "development.tls", "custom.global",
                                             "custom.tls", "start.sh", "cert.html.template"))}
REQUIRED = {"VERSION", "SHA256SUMS", "docker-compose.yml", ".env.example", "models.yaml", "images/images.txt",
            "model-manifests/asr.sha256", "model-manifests/mt.sha256", *CADDY,
            *("scripts/"+n+".sh" for n in ("lib","upgrade","install","backup_now","restore","rotate_key"))}
OPTIONAL = {"images/reuse.txt", "docs/运维说明.md", "licenses/models/README.md", "licenses/models/SOURCES.json",
            *("ops-agent/"+n for n in ("ops_agent.py","aireview-ops.service","install_ops_agent.sh","README.md",
                "upgrade_agent.py","aireview-upgrade.service","install_upgrade_agent.sh","release_package.py")),
            *("downloads/windows/"+n for n in ("version.json","ShanghengInvoice-x64-setup.exe",
              "ShanghengInvoice-x64-portable.zip","ShanghengInvoice-x64-ocr-setup.exe","ShanghengInvoice-x64-ocr-portable.zip")),
            "downloads/desktop/latest.json", "downloads/desktop/latest.json.sig"}
LIC = re.compile(r"licenses/models/(?:ner|embedding|ocr|asr|asr-punc|asr-seg|asr-spk|asr-vad|mt)/(?:LICENSE|LERT-LICENSE|LLAMA-CPP-LICENSE|MODEL_LICENSES\.md)")
DESKTOP = re.compile(fr"downloads/desktop/ShanghengSI-{V}-x64-setup\.exe")


class ReleaseError(ValueError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def _require(ok, code):
    if not ok:
        raise ReleaseError(code)


def _pairs(items):
    if len(dict(items)) != len(items):
        raise ValueError
    return dict(items)


def _json(data):
    return json.loads(data.decode("utf-8"), object_pairs_hook=_pairs)


def verify_signature(signature: bytes, *, public_key_pem: bytes) -> tuple[str, int]:
    try:
        _require(isinstance(public_key_pem, bytes) and 0 < len(public_key_pem) <= 4096, "TRUST_KEY")
        key = load_pem_public_key(public_key_pem)
        _require(isinstance(key, Ed25519PublicKey), "TRUST_KEY")
    except (ValueError, TypeError, UnsupportedAlgorithm):
        raise ReleaseError("TRUST_KEY") from None
    try:
        _require(isinstance(signature, bytes) and 0 < len(signature) <= 4096, "SIGNATURE_INVALID")
        e = _json(signature)
        _require(type(e) is dict and set(e) == {"schema","sha256","size_bytes","signature"} and e["schema"] == FORMAT,
                 "SIGNATURE_INVALID")
        digest, size = e["sha256"], e["size_bytes"]
        _require(type(digest) is str and re.fullmatch(HEX, digest) and type(size) is int and size > 0,
                 "SIGNATURE_INVALID")
        sig = base64.b64decode(e["signature"], validate=True)
        _require(len(sig) == 64, "SIGNATURE_INVALID")
        key.verify(sig, f"{FORMAT}\n{digest}\n{size}\n".encode("ascii"))
    except (TypeError, ValueError, KeyError, RecursionError, InvalidSignature):
        raise ReleaseError("SIGNATURE_INVALID") from None
    _require(size <= MAX_ARCHIVE, "ARCHIVE_LIMIT")
    return digest, size


class Reader:
    """有限长度的流式切片，可选散列；调用方不能通过负长度一次读入整包。"""
    def __init__(self, src, size, hash_it=False):
        self.src, self.left = src, size
        self.hash = hashlib.sha256() if hash_it else None

    def read(self, n):
        _require(n >= 0, "ARCHIVE_FORMAT")
        if n == 0 or self.left == 0:
            return b""
        b = self.src.read(min(n, self.left, BLOCK))
        _require(bool(b), "ARCHIVE_FORMAT")
        self.left -= len(b)
        if self.hash is not None:
            self.hash.update(b)
        return b


def _pump(body, *, keep=False, limit=BLOCK):
    if keep:
        _require(body.left <= limit, "ARCHIVE_LIMIT")
    out = bytearray()
    while body.left:
        b = body.read(BLOCK)
        if keep:
            out.extend(b)
    return bytes(out)


def _pax(raw):
    fields, offset = {}, 0
    while offset < len(raw):
        head = re.match(rb"([1-9][0-9]{0,3}) ", raw[offset:])
        _require(head, "ARCHIVE_FORMAT")
        end = offset + int(head[1])
        _require(offset + head.end() < end <= len(raw) and raw[end-1:end] == b"\n", "ARCHIVE_FORMAT")
        key, sep, value = raw[offset+head.end():end-1].partition(b"=")
        _require(sep and key in (b"path", b"mtime", b"atime", b"ctime") and key not in fields, "ARCHIVE_FORMAT")
        fields[key] = value.decode("utf-8")
        offset = end
    return fields.get(b"path")


def _scan(src, visit, *, cap, max_entries, image=False):
    """逐个 512B 头处理；先限制扩展头、单项和累计大小，避免 tarfile 自动分配任意长 PAX。"""
    total = count = 0
    seen = set()
    extended, renamed = False, None
    while True:
        h = src.read(512)
        _require(len(h) == 512, "ARCHIVE_FORMAT")
        if h == bytes(512):
            _require(not extended and src.read(512) == bytes(512), "ARCHIVE_FORMAT")
            # GNU tar 末尾补齐 10 KiB；拒绝拼接第二归档和未受控尾部。
            n = 0
            while tail := src.read(8192):
                n += len(tail)
                _require(n <= 64*1024 and not any(tail), "ARCHIVE_FORMAT")
            return total
        _require(h[257:263] in (b"ustar\0", b"ustar "), "ARCHIVE_FORMAT")
        t = tarfile.TarInfo.frombuf(h, "utf-8", "strict")
        count += 1
        total += (t.size+511)//512*512 + 512
        _require(t.size >= 0 and total <= cap and count <= max_entries, "ARCHIVE_LIMIT")
        body = Reader(src, t.size, hash_it=True)
        if t.type in (tarfile.GNUTYPE_LONGNAME, tarfile.XHDTYPE):
            _require(not extended and 0 < t.size <= 4096, "ARCHIVE_FORMAT")
            raw = _pump(body, keep=True, limit=4096)
            if t.type == tarfile.GNUTYPE_LONGNAME:
                _require(raw.endswith(b"\0") and b"\0" not in raw[:-1], "ARCHIVE_PATH")
                renamed = raw[:-1].decode("utf-8")
            else:
                renamed = _pax(raw)
            extended = True
        else:
            _require(t.type in (tarfile.REGTYPE, tarfile.AREGTYPE, tarfile.DIRTYPE) and not t.linkname, "ARCHIVE_PATH")
            _require(image or (t.uid == t.gid == 0 and not t.mode & 0o7002), "ARCHIVE_PATH")
            directory = t.type == tarfile.DIRTYPE
            _require(not directory or t.size == 0, "ARCHIVE_FORMAT")
            name = t.name if renamed is None else renamed
            if image and name.startswith("./"):
                name = name[2:]
            if directory:
                name = name.removesuffix("/")
            _require(name and len(name.encode()) <= 512 and not any(
                p in ("", ".", "..") for p in name.split("/")) and "\\" not in name and
                not any(ord(c) < 32 or ord(c) == 127 for c in name) and name not in seen, "ARCHIVE_PATH")
            seen.add(name)
            visit(name, directory, body)
            _require(body.left == 0, "ARCHIVE_FORMAT")
            extended, renamed = False, None
        pad = (-t.size) % 512
        if pad:
            _require(src.read(pad) == bytes(pad), "ARCHIVE_FORMAT")


def _version_key(v):
    ns, _, rc = v.partition("-rc")
    return (*map(int, ns.split(".")), not rc, int(rc or 0))


@dataclass(frozen=True)
class ReleaseInfo:
    version: str
    base_version: str | None
    built_images: dict[str, str]
    reused_images: dict[str, tuple[str, str]]
    unpacked_bytes: int
    caddy_hashes: dict[str, str]
    announcement: str | None = None


def _images(src, version):
    hashes, sizes, metadata, configs = {}, {}, {}, {}
    def member(name, directory, body):
        if directory:
            _require(name in ("blobs","blobs/sha256") or re.fullmatch(HEX,name), "IMAGE_MANIFEST")
            return
        keep = name in ("manifest.json", "index.json", "oci-layout", "repositories")
        _require(keep or re.fullmatch(fr"blobs/sha256/{HEX}|{HEX}\.json|{HEX}/(?:layer\.tar|json|VERSION)", name),
                 "IMAGE_MANIFEST")
        sizes[name] = body.left
        # docker save 的 config 可能是旧式根 JSON，也可能是 OCI blob。只暂读小对象，
        # 仅保留 Linux 镜像的层数；不返回配置、环境变量或任何层内容。
        possible_config = sizes[name] <= BLOCK and (name.startswith("blobs/sha256/") or
                                                     re.fullmatch(fr"{HEX}\.json", name))
        val = _pump(body, keep=keep or possible_config)
        hashes[name] = body.hash.hexdigest()
        if keep:
            metadata[name] = _json(val)
        elif possible_config:
            try:
                obj = _json(val)
            except (UnicodeError, ValueError, RecursionError):
                obj = None
            if isinstance(obj, dict) and obj.get("os") == "linux" and obj.get("architecture") in ("amd64", "arm64"):
                rootfs = obj.get("rootfs")
                ids = rootfs.get("diff_ids") if isinstance(rootfs, dict) and rootfs.get("type") == "layers" else None
                if isinstance(ids, list) and all(isinstance(i,str) and re.fullmatch("sha256:"+HEX, i) for i in ids):
                    configs[name] = (len(ids), obj["architecture"])
        if name.startswith("blobs/sha256/"):
            _require(name.rsplit("/",1)[1] == hashes[name], "IMAGE_MANIFEST")
    _scan(src, member, cap=MAX_EXPANDED, max_entries=8192, image=True)
    entries = metadata.get("manifest.json")
    _require(type(entries) is list and 1 <= len(entries) <= len(NAMES), "IMAGE_MANIFEST")
    images, tags = {}, set()
    for entry in entries:
        _require(type(entry) is dict, "IMAGE_MANIFEST")
        config, names, layers = entry.get("Config"), entry.get("RepoTags"), entry.get("Layers")
        _require(type(config) is str and config in hashes and re.fullmatch(
                 fr"(?:blobs/sha256/{HEX}|{HEX}\.json)", config) and hashes[config] in config, "IMAGE_MANIFEST")
        _require(type(names) is list and 0 < len(names) <= len(NAMES) and type(layers) is list and
                 all(type(p) is str and p in hashes and re.fullmatch(fr"blobs/sha256/{HEX}|{HEX}/layer\.tar", p)
                     for p in layers), "IMAGE_MANIFEST")
        arch = {"x86_64":"amd64","amd64":"amd64","aarch64":"arm64","arm64":"arm64"}.get(platform.machine().lower())
        _require(arch and configs.get(config) == (len(layers),arch), "IMAGE_MANIFEST")
        for tag in names:
            _require(type(tag) is str, "IMAGE_MANIFEST")
            tag = tag.removeprefix("docker.io/library/")
            _require(tag not in tags, "IMAGE_MANIFEST")
            component = next((n for n in NAMES if tag == f"aireview-{n}:{version}"), None)
            _require(component, "IMAGE_MANIFEST")
            tags.add(tag)
            images[component] = {"sha256:"+hashes[config]}
    if "index.json" in metadata:
        index = metadata["index.json"]
        _require(type(index) is dict and index.get("schemaVersion") == 2 and type(index.get("manifests")) is list,
                 "IMAGE_MANIFEST")
        for desc in index["manifests"]:
            _require(type(desc) is dict and re.fullmatch("sha256:"+HEX, str(desc.get("digest",""))), "IMAGE_MANIFEST")
            blob = "blobs/sha256/"+desc["digest"][7:]
            _require(blob in sizes and sizes[blob] == desc.get("size"), "IMAGE_MANIFEST")
            annotations = desc.get("annotations", {})
            _require(type(annotations) is dict, "IMAGE_MANIFEST")
            for key in ("io.containerd.image.name","org.opencontainers.image.ref.name"):
                if key in annotations:
                    value = annotations[key]
                    _require(type(value) is str and (value.removeprefix("docker.io/library/") in tags or
                             key == "org.opencontainers.image.ref.name" and value == version), "IMAGE_MANIFEST")
            ref = annotations.get("io.containerd.image.name") or annotations.get("org.opencontainers.image.ref.name", "")
            ref = ref.removeprefix("docker.io/library/")
            for component in images:
                if ref == f"aireview-{component}:{version}":
                    # containerd 使用与签名包同一标签的 OCI manifest/index ID；传统存储使用 config ID。
                    images[component].add(desc["digest"])
    if "repositories" in metadata:
        repos = metadata["repositories"]
        _require(type(repos) is dict and all(type(names) is dict and
                 all(f"{repo.removeprefix('docker.io/library/')}:{tag}" in tags for tag in names)
                 for repo, names in repos.items()), "IMAGE_MANIFEST")
    return images


def _inspect(src):
    hashes, metadata, image_sets = {}, {}, []
    dirs = {"caddy","scripts","ops-agent","docs","images","model-manifests","licenses","licenses/models",
            "downloads","downloads/windows","downloads/desktop",
            *("licenses/models/"+n for n in ("asr","asr-vad","asr-seg","asr-punc","asr-spk","embedding","ocr","mt","ner"))}
    root = version = base = announcement = None
    def member(path, directory, body):
        nonlocal root, version, base, announcement
        top, _, name = path.partition("/")
        if root is None:
            matched = ROOT.fullmatch(top)
            _require(matched, "ARCHIVE_PATH")
            root, version, base = top, matched[1], matched[2]
            _require(not base or _version_key(version) > _version_key(base), "ARCHIVE_MANIFEST")
        _require(top == root, "ARCHIVE_PATH")
        if directory:
            _require(not name or name in dirs, "ARCHIVE_PATH")
            return
        image_tar = name == f"images/aireview-images-{version}.tar"
        _require(name and (name in REQUIRED or name in OPTIONAL or LIC.fullmatch(name) or DESKTOP.fullmatch(name)
                 or image_tar), "ARCHIVE_PATH")
        if name == "docs/运维说明.md":
            head = body.read(min(body.left, 8192))
            # 旧版运维手册没有标记。只读首行的有界文本，不解释 HTML、链接或命令。
            prefix = b"<!-- shsi-release-note-v1 "
            if head.startswith(prefix):
                line, sep, _ = head.partition(b"\n")
                _require(sep and line.endswith(b" -->"), "ARCHIVE_MANIFEST")
                note = _json(line[len(prefix):-4])
                _require(type(note) is dict and set(note) == {"version", "text"} and note["version"] == version
                         and type(note["text"]) is str and 0 < len(note["text"]) <= 1600, "ARCHIVE_MANIFEST")
                announcement = note["text"]
            _pump(body)
        elif image_tar:
            image_sets.append(_images(body, version))
        else:
            keep = name in ("VERSION","SHA256SUMS","images/images.txt","images/reuse.txt")
            val = _pump(body, keep=keep, limit=BLOCK if name == "SHA256SUMS" else 8192)
            if keep:
                metadata[name] = val.decode("utf-8")
        hashes[name] = body.hash.hexdigest()

    unpacked = _scan(src, member, cap=MAX_EXPANDED, max_entries=2048)
    _require(REQUIRED <= hashes.keys() and metadata["VERSION"].strip() == version, "ARCHIVE_MANIFEST")
    sums = {}
    for line in metadata["SHA256SUMS"].splitlines():
        m = re.fullmatch(fr"({HEX})  \./(.+)", line)
        _require(m and m[2] not in sums, "ARCHIVE_MANIFEST")
        sums[m[2]] = m[1]
    _require(sums == {name: h for name, h in hashes.items() if name != "SHA256SUMS"}, "ARCHIVE_MANIFEST")
    built, reused = {}, {}
    for line in metadata["images/images.txt"].splitlines():
        m = re.fullmatch(fr"aireview-([a-z]+):({V}) (sha256:{HEX})", line)
        _require(m and m[1] in NAMES and m[2] == version and m[1] not in built, "IMAGE_MANIFEST")
        built[m[1]] = m[3]
    _require(bool(base) == ("images/reuse.txt" in metadata), "IMAGE_MANIFEST")
    for line in metadata.get("images/reuse.txt","").splitlines():
        m = re.fullmatch(fr"([a-z]+) ({V}) (sha256:{HEX})", line)
        _require(m and m[1] in NAMES and m[1] not in built and m[1] not in reused
                 and _version_key(m[2]) <= _version_key(base), "IMAGE_MANIFEST")
        reused[m[1]] = (m[2], m[3])
    _require(CORE <= built.keys() | reused.keys() and len(image_sets) == int(bool(built)), "IMAGE_MANIFEST")
    if built:
        _require(image_sets[0].keys() == built.keys() and all(
                 value in image_sets[0][name] for name,value in built.items()), "IMAGE_MANIFEST")
    return ReleaseInfo(version, base, built, reused, unpacked, {k:hashes[k] for k in sorted(CADDY)}, announcement)


def verify_archive(source, signature: bytes, *, public_key_pem: bytes,
                   expected_digest: str, expected_size: int) -> ReleaseInfo:
    """依赖方先流式核对临时文件；此处在同一文件描述符上复算所读取字节，始终不解包落盘。"""
    digest, size = verify_signature(signature, public_key_pem=public_key_pem)
    _require(digest == expected_digest and type(expected_size) is int and size == expected_size, "ARCHIVE_DIGEST")
    try:
        source.seek(0)
        compressed = Reader(source, size, hash_it=True)
        with gzip.GzipFile(fileobj=compressed, mode="rb") as archive:
            info = _inspect(archive)
        _require(compressed.left == 0 and not source.read(1) and compressed.hash.hexdigest() == digest, "ARCHIVE_DIGEST")
        return info
    except ReleaseError:
        raise
    except (OSError, EOFError, ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError,
            tarfile.TarError, zlib.error):
        raise ReleaseError("ARCHIVE_FORMAT") from None
