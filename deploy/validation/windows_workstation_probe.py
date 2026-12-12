"""Disposable Windows-runner exercise. Do not run on a personal machine."""
import ctypes as C
from ctypes import wintypes as W
import hashlib
import json
import os
from pathlib import Path
import ssl
import struct
import subprocess as sp
import sys
import tempfile
import time

def guard():
    assert os.name=="nt" and os.environ.get("GITHUB_ACTIONS")=="true" and os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted"
guard()
u=C.WinDLL("user32",use_last_error=True); k=C.WinDLL("kernel32",use_last_error=True); g=C.WinDLL("gdi32",use_last_error=True)
P=C.c_void_p; I=C.c_int; D=W.DWORD; B=W.BOOL
def fn(d,n,ret,*types):
    f=getattr(d,n); f.restype=ret; f.argtypes=types; return f
def ok(v,hint):
    if not v:raise RuntimeError(hint+" (Win32 "+str(C.get_last_error())+")")
    return v
class PE(C.Structure):
    _fields_=[("size",D),("usage",D),("pid",D),("heap",C.c_size_t),("module",D),("threads",D),("ppid",D),("prio",W.LONG),("flags",D),("exe",W.WCHAR*260)]
def child_of(pid,root):
    snap=fn(k,"CreateToolhelp32Snapshot",P,D,D)(2,0); e=PE();e.size=C.sizeof(e); pp={}
    try:
        yes=fn(k,"Process32FirstW",B,P,C.POINTER(PE))(snap,C.byref(e))
        while yes:
            pp[e.pid]=e.ppid;yes=fn(k,"Process32NextW",B,P,C.POINTER(PE))(snap,C.byref(e))
    finally:fn(k,"CloseHandle",B,P)(snap)
    seen=set()
    while pid and pid not in seen:
        if pid==root:return True
        seen.add(pid);pid=pp.get(pid)
    return False
CB=C.WINFUNCTYPE(B,P,W.LPARAM)
def windows(parent=None):
    found=[]
    @CB
    def cb(h,_):found.append(h);return True
    if parent: fn(u,"EnumChildWindows",B,P,CB,W.LPARAM)(parent,cb,0)
    else:fn(u,"EnumWindows",B,CB,W.LPARAM)(cb,0)
    return found
def label(h,cls=False):
    out=C.create_unicode_buffer(256)
    fn(u,"GetClassNameW" if cls else "GetWindowTextW",I,P,W.LPWSTR,I)(h,out,256)
    return out.value
def visible(h):return fn(u,"IsWindowVisible",B,P)(h)
def window(p,title):
    deadline=time.monotonic()+35
    while time.monotonic()<deadline:
        if p.poll() is not None:raise RuntimeError("Launcher ended before: "+title)
        for h in windows():
            if visible(h) and label(h)==title:
                pid=D();fn(u,"GetWindowThreadProcessId",D,P,C.POINTER(D))(h,C.byref(pid))
                if child_of(pid.value,p.pid):return h
        time.sleep(.2)
    raise RuntimeError("No visible scoped window: "+title)
def screenshot(h,output):
    r=W.RECT();ok(fn(u,"GetWindowRect",B,P,C.POINTER(W.RECT))(h,C.byref(r)),"window rect")
    w=r.right-r.left;y=r.bottom-r.top;assert 80<w<2000 and 40<y<1200
    dc=ok(fn(u,"GetWindowDC",P,P)(h),"window DC")
    mem=ok(fn(g,"CreateCompatibleDC",P,P)(dc),"memory DC")
    bmp=ok(fn(g,"CreateCompatibleBitmap",P,P,I,I)(dc,w,y),"bitmap")
    select=fn(g,"SelectObject",P,P,P);old=select(mem,bmp)
    try:
        ok(fn(u,"PrintWindow",B,P,P,W.UINT)(h,mem,2),"native render")
        select(mem,old);old=None
        header=struct.pack("<IiiHHIIiiII",40,w,y,1,32,0,w*y*4,0,0,0,0)
        pixels=C.create_string_buffer(w*y*4);info=C.create_string_buffer(header)
        ok(fn(g,"GetDIBits",I,P,P,W.UINT,W.UINT,P,P,W.UINT)(dc,bmp,0,y,pixels,info,0)==y,"read pixels")
        raw=pixels.raw
        colors=set(raw[i:i+3] for i in range(0,len(raw),4))
        assert len(colors)>=8,"Uniform render is not proof of UI"
        output.write_bytes(struct.pack("<2sIHHI",b"BM",54+len(raw),0,0,54)+header+raw)
        print(f"PASS scoped Win32 PrintWindow pixels {w}x{y}, {len(colors)} colors, SHA256 {hashlib.sha256(raw).hexdigest()}",flush=True)
    finally:
        if old:select(mem,old)
        fn(g,"DeleteObject",B,P)(bmp);fn(g,"DeleteDC",B,P)(mem);fn(u,"ReleaseDC",I,P,P)(h,dc)

def gui(repo):
    with tempfile.TemporaryDirectory(dir=os.environ["RUNNER_TEMP"]) as td:
        d=Path(td);fixture=d/"fictional-approved.tar.gz";fixture.write_bytes(b"oneclick synthetic UI only")
        local=d/"profile";cfg=local/"ShangHengSI-Release"/"workstation.json";cfg.parent.mkdir(parents=True)
        cfg.write_text(json.dumps(dict(key=str(d/"only-test.key"),verify_key=str(d/"only-test.pub"),server="https://127.0.0.1:1",ca=str(d/"only-test.crt"),user="fixture")),encoding="utf-8")
        env={**os.environ,"LOCALAPPDATA":str(local),"PY_PYTHON3":"3.12"}
        # No production source is imported or patched. This is the shipped .cmd and py launcher.
        cmd=repo/"deploy/scripts/publish_approved_release.cmd"
        p=sp.Popen([os.environ["COMSPEC"],"/d","/c",str(cmd)],cwd=d,env=env,creationflags=sp.CREATE_NEW_CONSOLE)
        try:
            dialog=window(p,"选择已获批的构建"); print("PASS shipped .cmd opened native file picker: "+label(dialog,True),flush=True)
            edits=[h for h in windows(dialog) if visible(h) and label(h,True)=="Edit"]
            parent=fn(u,"GetParent",P,P)
            edits=[h for h in edits if "ComboBox" in label(parent(h),True)]
            assert len(edits)==1,"Expected one filename Edit in picker, not a global keyboard target"
            buf=C.create_unicode_buffer(str(fixture))
            send=fn(u,"SendMessageW",C.c_ssize_t,P,W.UINT,W.WPARAM,W.LPARAM)
            ok(send(edits[0],12,0,C.addressof(buf)),"set fixture path")
            btn=fn(u,"GetDlgItem",P,P,I)(dialog,1)
            ok(btn,"file-picker OK")
            fn(u,"PostMessageW",B,P,W.UINT,W.WPARAM,W.LPARAM)(btn,0xF5,0,0)
            confirm=window(p,"签发并提交");assert label(confirm,True)=="TkTopLevel",label(confirm,True)
            time.sleep(.4);screenshot(confirm,Path(os.environ["RUNNER_TEMP"])/"oneclick-native-confirm.bmp")
            # Cancel the real digest prompt. Never sign or transmit anything based on an empty approval.
            ok(fn(u,"PostMessageW",B,P,W.UINT,W.WPARAM,W.LPARAM)(confirm,0x10,0,0),"cancel dialog")
            assert p.wait(timeout=15)==0 and not Path(str(fixture)+".sig").exists()
            print("PASS rendered Tk digest prompt and Cancel; original archive not signed",flush=True)
        finally:
            if p.poll() is None:
                sp.run(["taskkill","/PID",str(p.pid),"/T","/F"],capture_output=True)

class KEY(C.Structure):
    _fields_=[("down",B),("repeat",W.WORD),("vk",W.WORD),("scan",W.WORD),("ch",W.WCHAR),("state",D)]
class EVENT(C.Structure):
    _fields_=[("kind",W.WORD),("data",KEY)]
def feed(pid):
    # Attach ONLY to the fresh private harness console (not its caller or any existing workstation).
    k.FreeConsole()
    for _ in range(50):
        if fn(k,"AttachConsole",B,D)(pid):break
        time.sleep(.1)
    else:raise RuntimeError("Could not attach to newly created synthetic console")
    h=fn(k,"CreateFileW",P,W.LPCWSTR,D,D,P,D,D,P)("CONIN$",0xC0000000,3,None,3,0,None)
    assert h not in (None,C.c_void_p(-1).value)
    try:
        text="sample\rsample\r"
        records=(EVENT*(2*len(text)))()
        for i,c in enumerate(text):
            for j in range(2):
                rec=records[2*i+j];rec.kind=1
                rec.data=KEY(j==0,1,13 if c=="\r" else ord(c.upper()),0,c,0)
        wrote=D()
        ok(fn(k,"WriteConsoleInputW",B,P,P,D,C.POINTER(D))(h,records,len(records),C.byref(wrote)) and wrote.value==len(records),"feed synthetic private console")
    finally:fn(k,"CloseHandle",B,P)(h);k.FreeConsole()

def smoke(repo):
    # Windows getpass deliberately reads CONIN$, not stdin. Use actual private console input,
    # preserving the existing test's code, TLS and cookie/CSRF endpoints.
    p=sp.Popen([sys.executable,str(repo/"deploy/validation/oneclick_staging_probe.py")],stdout=sp.PIPE,stderr=sp.PIPE,creationflags=sp.CREATE_NEW_CONSOLE)
    try:
        helper=sp.run([sys.executable,__file__,"feed",str(p.pid)],capture_output=True,timeout=12)
        assert helper.returncode==0,helper.stderr[-400:]
        out,err=p.communicate(timeout=70)
        if p.returncode:raise RuntimeError("Existing Windows CLI smoke failed: "+repr(err[-1500:]))
        assert b"PASS independent approved digest" in out
        print("PASS unmodified CLI smoke: actual Ed25519, loopback TLS/CSRF, repeated staging without retransmit; private synthetic input only")
    finally:
        if p.poll() is None:sp.run(["taskkill","/PID",str(p.pid),"/T","/F"],capture_output=True)

if __name__=="__main__":
    if sys.argv[1]=="feed": feed(int(sys.argv[2]))
    elif sys.argv[1]=="gui":gui(Path(sys.argv[2]).resolve())
    else:smoke(Path(sys.argv[2]).resolve())
