"""Read-only checks for the previous local supervisor."""
import ctypes,re
def alive(pid):
    if type(pid) is not int or pid<=0:return False
    h=ctypes.windll.kernel32.OpenProcess(0x1000,False,pid)
    if not h:return False
    try:
        code=ctypes.c_ulong()
        return bool(ctypes.windll.kernel32.GetExitCodeProcess(h,ctypes.byref(code)) and code.value==259)
    finally:ctypes.windll.kernel32.CloseHandle(h)
def good_status(s,now,pid_alive):
    return bool(s.get("state")=="WATCHING" and s.get("single_sender") is True and s.get("pid") and pid_alive
        and set(s.get("scopes",{}))=={"MARIO","FOOTBALL-GROUP"} and 0<=now-s.get("at",0)<=5 and re.fullmatch("[0-9a-f]{32}",s.get("grant","")))
