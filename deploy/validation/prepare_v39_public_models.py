"""V39-Z: fetch only approved official, immutable public-model inputs; never accept URLs from the caller."""
import hashlib
import json
import os
import re
import shutil
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from urllib.error import HTTPError, URLError

ROOT=Path(__file__).resolve().parents[2]
AUDIT=ROOT/"docs/v2/reports/ner-selection/audit.json"
BGE="https://huggingface.co/BAAI/bge-m3/resolve/5617a9f61b028005a4858fdac845db406aefb181/onnx/"
GLINER="443d26d654e0324125a96bebd8e796c14ff2efe6"
ENCODER="a0484667b22365f84929a935b5e50a51f71f159d"
BGE_DATA={"model.onnx":(724923,"f84251230831afb359ab26d9fd37d5936d4d9bb5d1d5410e66442f630f24435b"),
    "model.onnx_data":(2266820608,"1eebfb28493f67bba03ce0ef64bfdc7fc5a3bd9d7493f818bb1d78cd798416b4"),
    "tokenizer.json":(17082821,"6710678b12670bc442b99edc952c4d996ae309a7020c1fa0096dd245c2faf790"),
    # Original download record lists the size; Git blob 3cdc05e5f550d8bd136f28efcea0ad5e6b4169c8 at this exact upstream commit.
    "Constant_7_attr__value":(65552,"cdf16f72c5d07b36484056e601ed9687f78477e5d85cee85a34f2406b7fb5906")}
NAMES={"ner":{"model.onnx","tokenizer.json","tokenizer_config.json","special_tokens_map.json","added_tokens.json","gliner_config.json"},"embedding":{"model.onnx","tokenizer.json"}}

def sources(group):
    if group=="embedding":
        return [(n,BGE+n,size,sha) for n,(size,sha) in BGE_DATA.items()]
    spec={"urchade/gliner_multi-v2.1":(GLINER,"gliner",{"model.safetensors","gliner_config.json"}),
          "microsoft/mdeberta-v3-base":(ENCODER,"encoder",{"spm.model","config.json","tokenizer_config.json"})}
    entries=[]
    for v in json.loads(AUDIT.read_text())["downloads"]:
        if v["model"] not in spec: continue
        rev,d,names=spec[v["model"]]; name=v["file"]
        if name not in names: continue
        url="https://huggingface.co/"+v["model"]+"/resolve/"+rev+"/"+name
        if v["source"]!=url or v["revision"]!=rev: raise ValueError("unapproved source")
        entries.append((d+"/"+name,url,v["bytes"],v["sha256"]))
    if len(entries)!=5: raise ValueError("incomplete input inventory")
    return entries

def digest(path):
    with path.open("rb") as f: return hashlib.file_digest(f,"sha256").hexdigest()

def exact(path,n):
    actual={p.relative_to(path).as_posix() for p in path.rglob("*") if not p.is_dir()}
    if actual!=set(n) or any(p.is_symlink() for p in path.rglob("*")):
        raise ValueError("unexpected file or link in scoped inventory")

class OfficialCDN(HTTPRedirectHandler):
    def redirect_request(self,req,fp,code,msg,headers,url):
        u=urlsplit(url)
        if u.scheme!="https" or u.username or u.password or u.port not in (None,443) or not (
                u.hostname=="huggingface.co" or u.hostname in {"cas-bridge.xethub.hf.co","us.aws.cdn.hf.co"} or
                re.fullmatch(r"cdn-lfs(?:-[a-z0-9-]+)?\.(?:hf\.co|huggingface\.co)",u.hostname or "")):
            raise ValueError("redirect outside official distribution hosts: "+str(u.hostname))
        return super().redirect_request(req,fp,code,msg,headers,url)

def fetch(group,cache):
    cache.mkdir(parents=True,exist_ok=True); spec=sources(group)
    for name,url,size,sha in spec:
        out=cache/name; out.parent.mkdir(exist_ok=True)
        if out.is_file() and not out.is_symlink() and out.stat().st_size==size and digest(out)==sha:
            print("verified cached input",group,name,flush=True);continue
        if out.exists() or out.is_symlink():raise ValueError("untrusted cached input: "+name)
        tmp=out.with_suffix(out.suffix+".partial")
        for i in range(3):
            try:
                # No credentials or user data; never print signed transient redirect URLs or auth headers.
                request=Request(url+"?download=true",headers={"User-Agent":"ShangHengSI-offline-model-verifier/1","Accept-Encoding":"identity"})
                h=hashlib.sha256(); n=0
                with build_opener(OfficialCDN()).open(request,timeout=180) as r, tmp.open("xb") as f:
                    while block:=r.read(1<<20):
                        n+=len(block)
                        if n>size:raise ValueError("input exceeds approved size: "+name)
                        h.update(block);f.write(block)
                if n!=size or h.hexdigest()!=sha:raise ValueError("input checksum failed: "+name)
                tmp.replace(out);print("verified official input",group,name,n,sha,flush=True);break
            except (HTTPError,URLError,TimeoutError,ConnectionError) as e:
                tmp.unlink(missing_ok=True); print("transient input failure",name,getattr(e,"code",type(e).__name__),flush=True)
                if i==2:raise RuntimeError("official input unavailable: "+name) from None
                time.sleep(3*(i+1))
    exact(cache,(n for n,*_ in spec))

def publish(group,src,dest):
    verified=[]; bad=[]
    for line in (ROOT/"backend/models"/group/"MANIFEST.sha256").read_text().splitlines():
        sha,name=line.split()
        if name not in NAMES[group] or not re.fullmatch("[0-9a-f]{64}",sha): raise ValueError("invalid manifest entry")
        p=src/name
        got=digest(p) if p.is_file() and not p.is_symlink() else "MISSING"
        print(("MATCH" if got==sha else "MISMATCH"),group,name,"expected="+sha,"actual="+got,flush=True)
        (verified if got==sha else bad).append(name)
    if bad or set(verified)!=NAMES[group] or len(verified)!=len(NAMES[group]): raise ValueError("model not publishable: "+group)
    dest.mkdir(parents=True,exist_ok=False)
    for name in verified: shutil.copyfile(src/name,dest/name)
    exact(dest,NAMES[group])

def main():
    if os.environ.get("SHSI_Z_PUBLIC_MODELS")!="approved-official-only" or os.environ.get("RUNNER_ENVIRONMENT")!="github-hosted":
        sys.exit("explicit isolated public model preparation required")
    cmd,group=sys.argv[1:3]
    if group not in NAMES: sys.exit("unsupported model")
    base=Path(os.environ["RUNNER_TEMP"])
    if cmd=="fetch":fetch(group,base/"shsi-official-sources"/group)
    elif cmd=="publish":publish(group,base/"shsi-build-output"/group,base/"shsi-public-models"/group)
    else:sys.exit("unsupported action")

if __name__=="__main__":main()
