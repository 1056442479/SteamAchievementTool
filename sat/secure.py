"""云存储密钥的安全存放：**DPAPI 加密 + 用户环境变量**，不落任何程序配置文件。

为什么这样做
------------
* 密钥写进 ``config.json`` 之类的程序配置 = 明文躺在磁盘上，谁看到目录都能拿走；
* 这里改成：先用 **Windows DPAPI**（``CryptProtectData``）加密，密钥由当前
  登录用户的凭据派生 —— **只有同一台机器的同一个用户**能解开，复制走密文也没用；
* 密文再写进 **当前用户的环境变量**（``HKCU\\Environment``），所以既不进程序配置文件，
  也不会出现在进程命令行里；界面上只显示尾号（``****abcd``），日志/报错一律脱敏。

格式
----
环境变量的值形如 ``dpapi:<base64(密文)>``。也兼容用户手工设置的**明文 JSON**
（有些人不喜欢自动写环境变量，可以自己 ``setx`` 一个 JSON 进去）。
"""

from __future__ import annotations

import base64
import ctypes
import json
import os
from ctypes import wintypes
from typing import Dict, Optional

__all__ = [
    "protect", "unprotect", "save_secret", "load_secret", "clear_secret",
    "secret_source", "mask", "env_name",
]

_PREFIX = "dpapi:"
ENV_ROOT = "SAT_CLOUD_"
_CRYPTPROTECT_UI_FORBIDDEN = 0x01
_ENTROPY = b"SteamAchieveTool.cloud.v1"      # 附加熵：别的程序即使拿到密文也解不开


class SecretError(RuntimeError):
    """密钥保存/读取失败（消息里不能带任何密钥内容）。"""


# --------------------------------------------------------------------------
# DPAPI
# --------------------------------------------------------------------------


class _DataBlob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _crypt32():
    return ctypes.WinDLL("crypt32", use_last_error=True)


def _kernel32():
    return ctypes.WinDLL("kernel32", use_last_error=True)


def _make_blob(data: bytes) -> _DataBlob:
    buffer = ctypes.create_string_buffer(data, len(data))
    return _DataBlob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char)))


def _take_blob(blob: _DataBlob) -> bytes:
    try:
        return ctypes.string_at(blob.pbData, blob.cbData)
    finally:
        _kernel32().LocalFree(blob.pbData)


def protect(data: bytes, entropy: bytes = _ENTROPY) -> bytes:
    """用当前用户的 DPAPI 凭据加密。"""
    if os.name != "nt":
        raise OSError("DPAPI 只在 Windows 上可用")
    crypt32 = _crypt32()
    crypt32.CryptProtectData.argtypes = [
        ctypes.POINTER(_DataBlob), wintypes.LPCWSTR, ctypes.POINTER(_DataBlob),
        ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_DataBlob)]
    crypt32.CryptProtectData.restype = wintypes.BOOL
    source = _make_blob(data)
    ent = _make_blob(entropy)
    out = _DataBlob()
    ok = crypt32.CryptProtectData(ctypes.byref(source), None, ctypes.byref(ent),
                                  None, None, _CRYPTPROTECT_UI_FORBIDDEN,
                                  ctypes.byref(out))
    if not ok:
        raise OSError(f"CryptProtectData 失败（错误码 {ctypes.get_last_error()}）")
    return _take_blob(out)


def unprotect(token: bytes, entropy: bytes = _ENTROPY) -> bytes:
    """解开 DPAPI 密文；换了用户或换了机器就会失败（这正是我们要的）。"""
    if os.name != "nt":
        raise OSError("DPAPI 只在 Windows 上可用")
    crypt32 = _crypt32()
    crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_DataBlob), ctypes.POINTER(wintypes.LPWSTR),
        ctypes.POINTER(_DataBlob), ctypes.c_void_p, ctypes.c_void_p,
        wintypes.DWORD, ctypes.POINTER(_DataBlob)]
    crypt32.CryptUnprotectData.restype = wintypes.BOOL
    source = _make_blob(token)
    ent = _make_blob(entropy)
    out = _DataBlob()
    ok = crypt32.CryptUnprotectData(ctypes.byref(source), None, ctypes.byref(ent),
                                    None, None, _CRYPTPROTECT_UI_FORBIDDEN,
                                    ctypes.byref(out))
    if not ok:
        raise OSError(f"CryptUnprotectData 失败（错误码 {ctypes.get_last_error()}）")
    return _take_blob(out)


# --------------------------------------------------------------------------
# 用户环境变量（HKCU\Environment）
# --------------------------------------------------------------------------


def env_name(provider: str) -> str:
    """``aliyun`` → ``SAT_CLOUD_ALIYUN``。"""
    return f"{ENV_ROOT}{provider.upper()}"


def _read_user_env(name: str) -> str:
    if os.name != "nt":
        return ""
    try:
        import winreg                                            # noqa: PLC0415
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
            value, _kind = winreg.QueryValueEx(key, name)
            return str(value or "")
    except (OSError, ValueError):
        return ""


def _write_user_env(name: str, value: str) -> None:
    import winreg                                                # noqa: PLC0415
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0,
                            winreg.KEY_SET_VALUE) as key:
            winreg.SetValueEx(key, name, 0, winreg.REG_SZ, value)
        os.environ[name] = value                                 # 当前进程立即生效
        _broadcast()
        return
    except OSError as first_error:
        # 少数环境不允许直接写注册表，退一步用 setx（写的是同一个位置）
        try:
            import subprocess                                    # noqa: PLC0415
            result = subprocess.run(["setx", name, value], capture_output=True,
                                    text=True, timeout=15)
            if result.returncode == 0:
                os.environ[name] = value
                return
        except (OSError, subprocess.SubprocessError):
            pass
        raise SecretError(
            f"写入用户环境变量失败（{name}）。\n"
            f"可以手动执行：\n    setx {name} \"<加密后的值>\"") from first_error


def manual_command(provider: str, payload: Dict[str, object]) -> str:
    """把「手动写入环境变量」的完整命令拼出来（界面上给用户复制用）。"""
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    token = _PREFIX + base64.b64encode(protect(raw)).decode("ascii")
    return f'setx {env_name(provider)} "{token}"'


def _delete_user_env(name: str) -> None:
    import winreg                                                # noqa: PLC0415
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0,
                            winreg.KEY_SET_VALUE) as key:
            winreg.DeleteValue(key, name)
    except OSError:
        pass
    os.environ.pop(name, None)
    _broadcast()


def _broadcast() -> None:
    """告诉其它进程环境变量变了（新开的进程才会读到新值）。"""
    if os.name != "nt":
        return
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        HWND_BROADCAST, WM_SETTINGCHANGE, SMTO_ABORTIFHUNG = 0xFFFF, 0x001A, 0x0002
        user32.SendMessageTimeoutW(HWND_BROADCAST, WM_SETTINGCHANGE, 0,
                                   ctypes.c_wchar_p("Environment"),
                                   SMTO_ABORTIFHUNG, 3000, None)
    except OSError:
        pass


# --------------------------------------------------------------------------
# 对外接口
# --------------------------------------------------------------------------


def save_secret(provider: str, payload: Dict[str, object]) -> str:
    """加密保存；返回环境变量名。**不会**写进任何程序配置文件。"""
    name = env_name(provider)
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    token = _PREFIX + base64.b64encode(protect(raw)).decode("ascii")
    _write_user_env(name, token)
    return name


def load_secret(provider: str) -> Dict[str, object]:
    """读取并解密；没有或解不开就返回空字典。"""
    name = env_name(provider)
    raw = os.environ.get(name) or _read_user_env(name)
    if not raw:
        return {}
    if raw.startswith(_PREFIX):
        try:
            data = unprotect(base64.b64decode(raw[len(_PREFIX):]))
        except (OSError, ValueError):
            return {}
    else:
        data = raw.encode("utf-8")               # 用户自己 setx 的明文 JSON
    try:
        payload = json.loads(data.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def clear_secret(provider: str) -> None:
    _delete_user_env(env_name(provider))


def secret_source(provider: str) -> str:
    """密钥从哪来：``dpapi`` / ``plain`` / ``none``（用于界面提示）。"""
    name = env_name(provider)
    raw = os.environ.get(name) or _read_user_env(name)
    if not raw:
        return "none"
    return "dpapi" if raw.startswith(_PREFIX) else "plain"


def mask(value: Optional[str], keep: int = 4) -> str:
    """脱敏显示：``LTAI5tQ****abcd``。任何要显示/记录密钥的地方都必须过这个函数。"""
    text = str(value or "")
    if not text:
        return "（未设置）"
    if len(text) <= keep:
        return "*" * len(text)
    return f"{text[:4]}{'*' * 6}{text[-keep:]}"
