import subprocess, sys, struct
ADB=[str(__import__("pathlib").Path(__file__).resolve().parents[2] / "outils" / "adb" / "adb.exe"),"-s","127.0.0.1:16384"]
PID=subprocess.run(ADB+["shell","pidof","nullsroyale.rel.free"],capture_output=True,text=True).stdout.strip()
def rd(addr,n):
    a=addr//16*16; off=addr-a; cnt=(off+n+15)//16
    out=subprocess.run(ADB+["exec-out",f"su -c 'dd if=/proc/{PID}/mem bs=16 skip={a//16} count={cnt} 2>/dev/null'"],capture_output=True).stdout
    return out[off:off+n]
def q(b,o): return struct.unpack_from('<Q',b,o)[0]
def u(b,o): return struct.unpack_from('<I',b,o)[0]
def i(b,o): return struct.unpack_from('<i',b,o)[0]
