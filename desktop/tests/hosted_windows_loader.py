"""Isolated CI only: distinguish a Windows loader failure from a certificate decision.

Read the EXE import table and check names against Windows' real exports. No process injection,
editing the candidate binary or execution of certificate input. Only signed OS libraries are loaded from System32;
never load arbitrary repo-supplied DLLs.
"""
import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import sys
import subprocess
import time
import tempfile
import xml.etree.ElementTree as ET

import pefile

def main():
    assert os.name=="nt" and os.getenv("RUNNER_ENVIRONMENT")=="github-hosted" and os.getenv("SHSI_TLS_FIXTURE")=="1"
    system=Path(os.environ["WINDIR"],"System32").resolve()
    k=ctypes.WinDLL("kernel32",use_last_error=True)
    load=k.LoadLibraryExW;load.argtypes=[wintypes.LPCWSTR,wintypes.HANDLE,wintypes.DWORD];load.restype=wintypes.HMODULE
    proc=k.GetProcAddress;proc.argtypes=[wintypes.HMODULE,ctypes.c_void_p];proc.restype=ctypes.c_void_p
    free=k.FreeLibrary;free.argtypes=[wintypes.HMODULE];free.restype=wintypes.BOOL
    print("OS build",sys.getwindowsversion().build,flush=True)
    if len(sys.argv)==4 and sys.argv[1]=="--offline-start":
        fixture=Path(sys.argv[2]).resolve();product=Path(sys.argv[3]).resolve()
        assert fixture.name=="hosted_webview_tls_probe.exe" and product.name=="shangheng-si-desktop.exe"
        guard=subprocess.run([str(fixture),"--check-empty-default"],capture_output=True,text=True,timeout=15)
        print("relinked QA host reached Rust main",guard.returncode==0,flush=True)
        assert guard.returncode==0 and guard.stdout.strip()=="fixture-no-compiled-server"
        return check_offline_window(product)
    assert len(sys.argv)==3
    product=Path(sys.argv[2]).resolve()
    product_manifest=None
    for path in map(Path,sys.argv[1:]):
        assert path.name in ("hosted_webview_tls_probe.exe","shangheng-si-desktop.exe")
        image=pefile.PE(str(path),fast_load=True)
        image.parse_data_directories(directories=[pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_IMPORT"]])
        image.parse_data_directories(directories=[pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_RESOURCE"]])
        manifests=[]
        for grp in getattr(getattr(image,"DIRECTORY_ENTRY_RESOURCE",None),"entries",[]):
            if grp.id!=24:continue  # RT_MANIFEST
            for name in grp.directory.entries:
                if name.id!=1:continue
                for lang in name.directory.entries:
                    e=lang.data.struct
                    manifests.append(image.get_data(e.OffsetToData,e.Size))
        xml=ET.fromstring(manifests[0]) if len(manifests)==1 else None
        v6=bool(xml is not None and any(it.get("name","").lower()=="microsoft.windows.common-controls" and
             it.get("version","").startswith("6.") for it in xml.iter()))
        print("EXE",path.name,"activation manifest count",len(manifests),"common-controls v6",v6,flush=True)
        if path.resolve()==product and v6:product_manifest=manifests[0]
        missing=[]
        for dll in image.DIRECTORY_ENTRY_IMPORT:
            lib=dll.dll.decode("ascii")
            assert Path(lib).name==lib
            # LOAD_LIBRARY_SEARCH_SYSTEM32; API-set contracts resolve through the Windows loader as usual.
            handle=load(lib,None,0x800)
            if not handle:
                missing.append((lib,"library",ctypes.get_last_error()));continue
            try:
                for symbol in dll.imports:
                    addr=ctypes.cast(ctypes.c_char_p(symbol.name),ctypes.c_void_p) if symbol.name else ctypes.c_void_p(symbol.ordinal)
                    if not proc(handle,addr):
                        missing.append((lib,symbol.name.decode("ascii") if symbol.name else "#"+str(symbol.ordinal),ctypes.get_last_error()))
            finally:free(handle)
        print("EXE",path.name,"DLL groups",len(image.DIRECTORY_ENTRY_IMPORT),"unresolved direct imports",missing,flush=True)
    # QA examples do not necessarily inherit Cargo's application manifest link directives. Reuse the
    # shipped EXE's own activation manifest at the ordinary link step, never replace the product binary.
    assert product_manifest is not None,"candidate lacks the expected Common Controls v6 manifest"
    (Path(os.environ["RUNNER_TEMP"])/"shsi-candidate-activation.manifest").write_bytes(product_manifest)

def check_offline_window(product):
    assert not (Path(os.environ["LOCALAPPDATA"])/"com.shangheng.si"/"server-config.json").exists()
    # Start the unmodified real binary with no server, real data or device token configured.
    with subprocess.Popen([str(product)],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL) as app:
        try:
            ui=ctypes.WinDLL("user32");seen=[]
            callback_type=ctypes.WINFUNCTYPE(wintypes.BOOL,wintypes.HWND,wintypes.LPARAM)
            @callback_type
            def check(hwnd,_):
                pid=wintypes.DWORD();ui.GetWindowThreadProcessId(hwnd,ctypes.byref(pid))
                if pid.value==app.pid:
                    buf=ctypes.create_unicode_buffer(256);ui.GetWindowTextW(hwnd,buf,len(buf))
                    if "商衡" in buf.value or "服务器设置" in buf.value:seen.append(True)
                return True
            for _ in range(80):
                ui.EnumWindows(check,0)
                if seen or app.poll() is not None:break
                time.sleep(.15)
            print("unmodified offline product window",bool(seen),"exit",app.poll(),flush=True)
            assert seen,"no unconfigured candidate UI"
        finally:
            if app.poll() is None:app.terminate()
if __name__=="__main__":main()
