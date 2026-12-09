"""Isolated CI only: distinguish a Windows loader failure from a certificate decision.

Read the EXE import table and check names against Windows' real exports. No process injection,
binary editing or execution of fixture input. Only signed OS libraries are loaded from System32;
never load arbitrary repo-supplied DLLs.
"""
import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import sys

import pefile

def main():
    assert os.name=="nt" and os.getenv("RUNNER_ENVIRONMENT")=="github-hosted" and os.getenv("SHSI_TLS_FIXTURE")=="1"
    system=Path(os.environ["WINDIR"],"System32").resolve()
    k=ctypes.WinDLL("kernel32",use_last_error=True)
    load=k.LoadLibraryExW;load.argtypes=[wintypes.LPCWSTR,wintypes.HANDLE,wintypes.DWORD];load.restype=wintypes.HMODULE
    proc=k.GetProcAddress;proc.argtypes=[wintypes.HMODULE,ctypes.c_void_p];proc.restype=ctypes.c_void_p
    free=k.FreeLibrary;free.argtypes=[wintypes.HMODULE];free.restype=wintypes.BOOL
    print("OS build",sys.getwindowsversion().build,flush=True)
    for path in map(Path,sys.argv[1:]):
        assert path.name in ("hosted_webview_tls_probe.exe","shangheng-si-desktop.exe")
        image=pefile.PE(str(path),fast_load=True)
        image.parse_data_directories(directories=[pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_IMPORT"]])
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
if __name__=="__main__":main()
