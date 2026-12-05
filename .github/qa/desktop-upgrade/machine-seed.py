"""Generate only a disposable hosted-runner machine identity for gray OTA QA."""
import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import shutil
import subprocess
import sys

WIN = sys.platform == "win32"
IDENTIFIER = "com.vorto.vortoone"


def protect_windows(secret):
    class Blob(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_ubyte))]

    source = (ctypes.c_ubyte * len(secret)).from_buffer_copy(secret)
    crypt = ctypes.WinDLL("Crypt32", use_last_error=True).CryptProtectData
    crypt.argtypes = [ctypes.POINTER(Blob), wintypes.LPCWSTR, ctypes.c_void_p,
                      ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
    crypt.restype = wintypes.BOOL
    free = ctypes.WinDLL("kernel32", use_last_error=True).LocalFree
    free.argtypes = [ctypes.c_void_p]
    free.restype = ctypes.c_void_p
    result = Blob()
    # CRYPTPROTECT_UI_FORBIDDEN with the default current-user scope matches v0.3.22.
    if not crypt(ctypes.byref(Blob(len(source), source)), None, None, None, None, 1, ctypes.byref(result)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(result.data, result.size)
    finally:
        free(result.data)


def pair():
    openssl = shutil.which("openssl")
    if openssl is None and WIN:
        openssl = Path(os.environ["ProgramFiles"]) / "Git/usr/bin/openssl.exe"
        assert openssl.is_file(), "Git for Windows OpenSSL unavailable"
    assert openssl, "OpenSSL unavailable"
    private_der = subprocess.check_output([openssl, "genpkey", "-algorithm", "ED25519", "-outform", "DER"])
    public_der = subprocess.check_output(
        [openssl, "pkey", "-inform", "DER", "-pubout", "-outform", "DER"], input=private_der)
    private_prefix = bytes.fromhex("302e020100300506032b657004220420")
    public_prefix = bytes.fromhex("302a300506032b6570032100")
    assert len(private_der) == len(private_prefix) + 32 and private_der.startswith(private_prefix)
    assert len(public_der) == len(public_prefix) + 32 and public_der.startswith(public_prefix)
    return private_der[len(private_prefix):].hex().encode("ascii"), public_der[len(public_prefix):].hex()


def main():
    assert os.environ.get("CI") == "true" and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
    assert WIN or sys.platform == "linux"
    temp = Path(os.environ["RUNNER_TEMP"])
    base = Path(os.environ["LOCALAPPDATA" if WIN else "XDG_DATA_HOME"])
    if not WIN:
        assert base.is_relative_to(temp), "Expected isolated XDG storage under runner temp"
    folder = base / IDENTIFIER / "desktop-home" / "desktop-rollout"
    folder.mkdir(parents=True, mode=0o700, exist_ok=False)
    secret, public = pair()
    stored = protect_windows(secret) if WIN else secret
    with os.fdopen(os.open(folder / "machine-seed", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
        f.write(stored)
    code = ("win-" if WIN else "linux-") + public
    (temp / "public-machine-code.txt").write_text(code + "\n", encoding="ascii")
    print("Generated the public machine code artifact for device-only authorization.")


if __name__ == "__main__":
    main()
