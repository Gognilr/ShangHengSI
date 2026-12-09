"""小型虚构发布包：验证真实密码学边界与归档数据边界，始终使用内存，不解包。"""
import base64
import hashlib
import io
import json
import tarfile

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.ops import release_package as pkg


def _tar(entries, mode):
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode=mode, format=tarfile.GNU_FORMAT) as tf:
        for name, body in entries:
            info = tarfile.TarInfo(name)
            info.mode = 0o644
            if body is None:
                info.type = tarfile.SYMTYPE
                info.linkname = "not-a-member"
                tf.addfile(info)
            else:
                info.size = len(body)
                tf.addfile(info, io.BytesIO(body))
    return out.getvalue()


def _json(obj):
    return json.dumps(obj, separators=(",", ":")).encode("ascii")


def _sha(b):
    return hashlib.sha256(b).hexdigest()


@pytest.fixture
def key():
    private = Ed25519PrivateKey.generate()
    pem = private.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    return private, pem


def _signed(blob, private):
    digest, size = _sha(blob), len(blob)
    raw = private.sign(f"{pkg.FORMAT}\n{digest}\n{size}\n".encode())
    return _json({"schema":pkg.FORMAT, "sha256":digest, "size_bytes":size, "signature":base64.b64encode(raw).decode()})


def _fixture(*, full=False, flaw=""):
    version = "3.9.1"
    root = "aireview-" + version + ("" if full else "-from-3.9.0")
    files = {n: b"fixed synthetic release file\n" for n in pkg.REQUIRED-{"SHA256SUMS"}}
    files["VERSION"] = b"3.9.1\n"
    files["images/images.txt"] = b""
    if full:
        blobs, manifest, tags = {}, [], []
        for n in sorted(pkg.CORE):
            tag = f"aireview-{n}:{version}"
            config = _json({"architecture":"amd64", "os":"linux", "config":{"Labels":{"fixture":n}},
                            "rootfs":{"type":"layers", "diff_ids":[]}})
            digest = _sha(config)
            path = "blobs/sha256/"+digest
            blobs[path] = config
            manifest.append({"RepoTags":[tag], "Config":path, "Layers":[]})
            tags.append(f"{tag} sha256:{digest}\n")
        if flaw == "inner_tag":
            manifest[0]["RepoTags"] = ["unrelated:1"]
        blobs["manifest.json"] = _json(manifest)
        files["images/aireview-images-3.9.1.tar"] = _tar(blobs.items(), "w")
        files["images/images.txt"] = "".join(tags).encode()
    else:
        files["images/reuse.txt"] = "".join(f"{n} 3.8.0 sha256:{_sha(n.encode())}\n" for n in sorted(pkg.CORE)).encode()
    files["SHA256SUMS"] = "".join(_sha(b)+"  ./"+n+"\n" for n,b in sorted(files.items())).encode()
    if flaw == "manifest":
        files["Caddyfile"] += b"changed-after-manifest"
    entries = [(root+"/"+name,b) for name,b in files.items()]
    if flaw == "duplicate":
        entries.append((root+"/VERSION", b"3.9.1\n"))
    if flaw == "wrong_root":
        entries.append(("other-root/VERSION", b"not used"))
    if flaw == "link":
        entries.append((root+"/docs/运维说明.md", None))
    return _tar(entries, "w:gz")


def _verify(blob, key, signature=None):
    return pkg.verify_archive(io.BytesIO(blob), signature or _signed(blob,key[0]), public_key_pem=key[1],
                              expected_digest=_sha(blob), expected_size=len(blob))


@pytest.mark.parametrize("full", [False, True])
def test_release_verifies_all_members_and_image_provenance(full, key):
    got = _verify(_fixture(full=full), key)
    assert got.version == "3.9.1" and got.base_version == (None if full else "3.9.0")
    assert set(got.built_images if full else got.reused_images) == pkg.CORE
    assert got.caddy_hashes["Caddyfile"] == _sha(b"fixed synthetic release file\n")
    assert got.unpacked_bytes > 0


@pytest.mark.parametrize("flaw,wanted", [("link","ARCHIVE_PATH"), ("wrong_root","ARCHIVE_PATH"),
                                        ("duplicate","ARCHIVE_PATH"), ("manifest","ARCHIVE_MANIFEST"),
                                        ("inner_tag","IMAGE_MANIFEST")])
def test_signed_but_uncontrolled_or_inconsistent_archive_never_passes(flaw, wanted, key):
    with pytest.raises(pkg.ReleaseError) as e:
        _verify(_fixture(full=flaw=="inner_tag", flaw=flaw), key)
    assert e.value.code == wanted


def test_pin_digest_unsigned_and_expansion_fail_closed(key, monkeypatch):
    blob = _fixture()
    foreign = Ed25519PrivateKey.generate()
    for sig, reason in ((b"{}", "SIGNATURE_INVALID"), (_signed(blob,foreign), "SIGNATURE_INVALID"),
                        (_signed(b"other",key[0]), "ARCHIVE_DIGEST")):
        with pytest.raises(pkg.ReleaseError) as e:
            _verify(blob,key,sig)
        assert e.value.code == reason
    monkeypatch.setattr(pkg,"MAX_EXPANDED",2048)
    with pytest.raises(pkg.ReleaseError) as e:
        _verify(blob,key)
    assert e.value.code == "ARCHIVE_LIMIT"
