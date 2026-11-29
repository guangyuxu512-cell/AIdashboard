"""Per-user login startup; requires no administrator privileges."""

import hashlib
import os
import subprocess
import sys
import xml.etree.ElementTree as ET

from siyu_guard.guard import peer_command
from siyu_guard.storage import data_root


def value_name() -> str:
    identity = hashlib.sha256(os.path.normcase(str(data_root())).encode("utf-8")).hexdigest()[:12]
    return "SiyuWatchdog-" + identity


def enable_autostart() -> None:
    if os.name != "nt" or not getattr(sys, "frozen", False):
        raise RuntimeError("请使用安装包设置自启")
    import winreg
    action = subprocess.list2cmdline(peer_command("sentinel"))
    path = r"Software\Microsoft\Windows\CurrentVersion\Run"
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path, 0,
                        winreg.KEY_SET_VALUE | winreg.KEY_QUERY_VALUE) as key:
        try:
            existing, _ = winreg.QueryValueEx(key, value_name())
        except FileNotFoundError:
            existing = None
        if existing is not None and existing != action:
            raise RuntimeError("已有不同路径的自启项，请先处理旧版本")
        winreg.SetValueEx(key, value_name(), 0, winreg.REG_SZ, action)
    enable_periodic_recovery()


def enable_periodic_recovery() -> None:
    """Windows restarts the sentinel if both guard processes have exited."""
    name = value_name() + "-Recovery"
    command = peer_command("sentinel")
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    query = subprocess.run(["schtasks.exe", "/Query", "/TN", name, "/XML"],
                           stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                           creationflags=flags, timeout=15, check=False)
    if query.returncode == 0:
        try:
            xml = ET.fromstring(query.stdout)
            action = xml.find(".//{*}Actions/{*}Exec")
            executable = action.findtext("{*}Command") if action is not None else None
            arguments = action.findtext("{*}Arguments") if action is not None else None
            interval = xml.findtext(".//{*}Repetition/{*}Interval")
            run_level = xml.findtext(".//{*}Principals/{*}Principal/{*}RunLevel")
            logon_type = xml.findtext(".//{*}Principals/{*}Principal/{*}LogonType")
            if (not executable or os.path.normcase(os.path.abspath(executable)) != os.path.normcase(os.path.abspath(command[0]))
                    or arguments != "--sentinel" or interval != "PT2M"
                    or run_level not in (None, "LeastPrivilege") or logon_type != "InteractiveToken"):
                raise ValueError
            return
        except (ET.ParseError, ValueError, OSError):
            raise RuntimeError("已有不同配置的守护恢复计划，请先核查") from None
    create = subprocess.run(["schtasks.exe", "/Create", "/TN", name, "/SC", "MINUTE", "/MO", "2",
                             "/TR", subprocess.list2cmdline(command), "/RL", "LIMITED", "/IT"],
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            creationflags=flags, timeout=15, check=False)
    if create.returncode:
        raise RuntimeError("无法设置 Windows 守护恢复计划")
