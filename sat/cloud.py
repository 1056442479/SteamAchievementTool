"""云备份：阿里云 OSS / 腾讯云 COS / 七牛云 Kodo。

* 只用国内主流对象存储，**不含网盘类**（网盘要 OAuth 授权、还得申请开发者应用）；
* 密钥一律走 :mod:`sat.secure`（DPAPI 加密后存用户环境变量），**不写程序配置文件**；
* 纯标准库实现（``hmac`` + ``hashlib`` + ``urllib``），不引入任何 SDK 依赖；
* 远端目录按**游戏名**分层：``<前缀>/<游戏名>/<备份名>.zip``，备份目录先打包成 zip。

各家签名算法不同（都是 HMAC-SHA1，但拼法不一样），下面按官方文档实现。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from email.utils import formatdate
from io import BytesIO
from typing import Dict, Iterable, List, Optional, Tuple

from . import secure

__all__ = ["PROVIDERS", "CloudError", "get_client", "cloud_key", "zip_dir", "unzip_into",
           "upload_backup", "download_backup", "list_backups", "delete_backup",
           "describe_missing"]

_TIMEOUT = 30.0
DEFAULT_PREFIX = "SteamAchieveTool"


class CloudError(RuntimeError):
    """云操作失败（消息里不能带密钥）。"""


# --------------------------------------------------------------------------
# 各家的必填参数（界面按这个表弹表单；带 secret 的字段会脱敏显示）
# --------------------------------------------------------------------------

PROVIDERS: Dict[str, Dict[str, object]] = {
    "aliyun": {
        "label": "阿里云 OSS",
        "fields": [
            {"key": "access_key_id", "label": "AccessKey ID", "required": True},
            {"key": "access_key_secret", "label": "AccessKey Secret", "required": True,
             "secret": True},
            {"key": "bucket", "label": "Bucket 名称", "required": True},
            {"key": "endpoint", "label": "Endpoint（如 oss-cn-hangzhou.aliyuncs.com）",
             "required": True},
            {"key": "prefix", "label": "远端目录前缀", "required": False,
             "default": DEFAULT_PREFIX},
        ],
    },
    "tencent": {
        "label": "腾讯云 COS",
        "fields": [
            {"key": "secret_id", "label": "SecretId", "required": True},
            {"key": "secret_key", "label": "SecretKey", "required": True, "secret": True},
            {"key": "bucket", "label": "Bucket（形如 name-1250000000）", "required": True},
            {"key": "region", "label": "地域（如 ap-guangzhou）", "required": True},
            {"key": "prefix", "label": "远端目录前缀", "required": False,
             "default": DEFAULT_PREFIX},
        ],
    },
    "qiniu": {
        "label": "七牛云 Kodo",
        "fields": [
            {"key": "access_key", "label": "AccessKey", "required": True},
            {"key": "secret_key", "label": "SecretKey", "required": True, "secret": True},
            {"key": "bucket", "label": "空间名称", "required": True},
            {"key": "domain", "label": "绑定的下载域名（如 cdn.example.com）", "required": True},
            {"key": "prefix", "label": "远端目录前缀", "required": False,
             "default": DEFAULT_PREFIX},
        ],
    },
}


def describe_missing(provider: str) -> List[str]:
    """返回还没填的必填项名称（用于界面提示）。"""
    config = secure.load_secret(provider)
    missing = []
    for field in PROVIDERS.get(provider, {}).get("fields", []):
        if field.get("required") and not str(config.get(field["key"]) or "").strip():
            missing.append(str(field["label"]))
    return missing


# --------------------------------------------------------------------------
# 公共工具
# --------------------------------------------------------------------------


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii")


def _hmac_sha1(key, message) -> bytes:
    if isinstance(key, str):
        key = key.encode("utf-8")
    if isinstance(message, str):
        message = message.encode("utf-8")
    return hmac.new(key, message, hashlib.sha1).digest()


def _sha1_hex(data) -> str:
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha1(data).hexdigest()


def _quote(key: str) -> str:
    return urllib.parse.quote(key, safe="/~")


def cloud_key(game_name: str, backup_name: str, prefix: str = DEFAULT_PREFIX) -> str:
    """远端路径：``<前缀>/<游戏名>/<备份名>.zip``（游戏名里的非法字符会替换掉）。"""
    safe_game = "".join("_" if ch in '\\/:*?"<>|' else ch for ch in (game_name or "unknown"))
    safe_backup = "".join("_" if ch in '\\/:*?"<>|' else ch for ch in (backup_name or "backup"))
    return f"{prefix.strip('/')}/{safe_game.strip()}/{safe_backup}.zip"


def zip_dir(folder: str) -> bytes:
    """把一个备份目录打包成 zip（内存里做，不落临时文件）。"""
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for root, _dirs, files in os.walk(folder):
            for name in files:
                full = os.path.join(root, name)
                archive.write(full, os.path.relpath(full, folder))
    return buffer.getvalue()


def unzip_into(data: bytes, folder: str) -> int:
    """把 zip 解到目录里，返回文件数（跳过目录穿越条目）。"""
    os.makedirs(folder, exist_ok=True)
    count = 0
    with zipfile.ZipFile(BytesIO(data)) as archive:
        for info in archive.infolist():
            if info.is_dir():
                continue
            target = os.path.normpath(os.path.join(folder, info.filename))
            if not target.startswith(os.path.normpath(folder) + os.sep):
                continue                                    # 防目录穿越
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with archive.open(info) as src, open(target, "wb") as dst:
                dst.write(src.read())
            count += 1
    return count


# --------------------------------------------------------------------------
# 客户端
# --------------------------------------------------------------------------


class _Client:
    """共同部分：发请求 + 统一错误处理（**报错里绝不能出现密钥**）。"""

    label = "云存储"

    def __init__(self, config: Dict[str, object], timeout: float = _TIMEOUT):
        self.config = config
        self.timeout = float(timeout)
        self._opener = None

    def opener(self):
        """请求用的 opener。

        ⚠️ **默认绕开系统代理**：加速器/梯子往往会改 Windows 的系统代理，
        而 OSS 是国内直连的，走代理反而连不上（``URLError``）。
        真要给云存储配代理，单独设 ``config.json`` 的 ``cloud_proxy``。
        """
        if self._opener is None:
            proxy = str(self.config.get("cloud_proxy") or "").strip()
            handler = (urllib.request.ProxyHandler({"http": proxy, "https": proxy})
                       if proxy else urllib.request.ProxyHandler({}))
            self._opener = urllib.request.build_opener(handler)
        return self._opener

    # -- 由子类实现 --------------------------------------------------------

    def _url(self, key: str = "", query: str = "") -> str:
        raise NotImplementedError

    def _headers(self, method: str, key: str, query: str = "",
                 content_type: str = "") -> Dict[str, str]:
        raise NotImplementedError

    # -- 请求 --------------------------------------------------------------

    def _request(self, method: str, key: str = "", data: Optional[bytes] = None,
                 query: str = "", content_type: str = "") -> bytes:
        url = self._url(key, query)
        headers = self._headers(method, key, query, content_type)
        request = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with self.opener().open(request, timeout=self.timeout) as response:
                return response.read()
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = exc.read().decode("utf-8", "replace")[:300]
            except Exception:  # noqa: BLE001
                detail = ""
            hint = ""
            if exc.code == 403:
                hint = "（多半是 AccessKey/Secret 不对，或 Bucket 不属于这个账号）"
            elif exc.code == 404:
                hint = "（Bucket 名或 Endpoint 地域不对）"
            elif exc.code == 400:
                hint = "（Endpoint 与 Bucket 所在地域不匹配）"
            raise CloudError(
                f"{self.label} 返回 HTTP {exc.code}{hint}\n地址：{url}\n{detail}") from exc
        except urllib.error.URLError as exc:
            reason = getattr(exc, "reason", exc)
            raise CloudError(
                f"{self.label} 连不上：{reason}\n地址：{url}\n"
                "排查：① Endpoint 要填公网地址（带 -internal 的是阿里云内网地址，"
                "本地连不上）② 别把 Bucket 名重复写进 Endpoint "
                "③ 检查本机 DNS/防火墙") from exc
        except (OSError, ValueError) as exc:
            raise CloudError(f"{self.label} 连不上：{type(exc).__name__} {exc}\n地址：{url}") from exc

    # -- 对外 --------------------------------------------------------------

    def put(self, key: str, data: bytes, content_type: str = "application/zip") -> None:
        self._request("PUT", key, data, content_type=content_type)

    def get(self, key: str) -> bytes:
        return self._request("GET", key)

    def delete(self, key: str) -> None:
        self._request("DELETE", key)

    def list(self, prefix: str = "") -> List[str]:
        raise NotImplementedError

    def test(self, timeout: float = 8.0) -> str:
        """连通性自检：**一定会在这个时间内给结论**（不泄露密钥）。

        ⚠️ 为什么不用 ``urllib`` 的 timeout 就完事：它只作用于 socket 收发，
        **管不住 DNS 解析**，域名解析卡住时请求会永远挂着 —— 表现就是
        「点了测试连接一直停在测试中」。所以这里再加一层墙钟超时。
        """
        import threading

        self.timeout = float(timeout)
        outcome: Dict[str, object] = {}

        def run():
            try:
                self.list("")
            except CloudError as exc:
                outcome["error"] = str(exc)
            except Exception as exc:  # noqa: BLE001
                outcome["error"] = f"❌ {self.label} 出错：{type(exc).__name__}: {exc}"
            else:
                outcome["ok"] = True

        worker = threading.Thread(target=run, daemon=True)
        worker.start()
        worker.join(timeout)
        if worker.is_alive():
            return (f"❌ {self.label} 测试超时：{timeout:.0f} 秒内没有任何响应\n"
                    f"地址：{self._url('')}\n"
                    "排查：① Endpoint 要填公网地址（带 -internal 的是内网地址）\n"
                    "　　　② 本机能否解析该域名（可试 ping 一下）\n"
                    "　　　③ 防火墙/安全软件是否拦了出站 HTTPS")
        if outcome.get("ok"):
            return f"✅ {self.label} 连接正常，密钥可用"
        return str(outcome.get("error") or f"❌ {self.label} 未知错误")


def normalize_endpoint(endpoint: str, bucket: str = "") -> str:
    """把用户从控制台复制来的 Endpoint 收拾成能用的主机名。

    常见粘贴错误：带了 ``https://``、带路径、**带 Bucket 前缀**、
    或者粘了**内网地址**（``oss-cn-hangzhou-internal.aliyuncs.com``，本地连不上）。
    """
    host = str(endpoint or "").strip()
    host = host.replace("https://", "").replace("http://", "").split("/")[0].strip()
    if "@" in host:                                   # 去掉可能带的 AccessKey@
        host = host.split("@")[-1]
    bucket = str(bucket or "").strip()
    if bucket and host.startswith(bucket + "."):
        host = host[len(bucket) + 1:]                 # 重复写了 Bucket 名
    # 内网 Endpoint 本地连不上，换成同地域的公网地址
    if "-internal." in host:
        host = host.replace("-internal.", ".")
    return host


class AliyunOSS(_Client):
    """阿里云 OSS：``Authorization: OSS <AK>:<base64(HMAC-SHA1(SK, StringToSign))>``。"""

    label = "阿里云 OSS"

    def _host(self) -> str:
        return normalize_endpoint(str(self.config.get("endpoint") or ""),
                                  str(self.config.get("bucket") or ""))

    def _url(self, key: str = "", query: str = "") -> str:
        bucket = str(self.config.get("bucket") or "").strip()
        path = f"/{_quote(key)}" if key else "/"
        return f"https://{bucket}.{self._host()}{path}" + (f"?{query}" if query else "")

    # 官方文档规定：只有**子资源**（以及 x-oss- 开头的参数）才拼进
    # CanonicalizedResource。`prefix` / `max-keys` / `marker` / `delimiter`
    # 这些**普通查询参数不参与签名** —— 之前把它们签进去了，所以签名对不上。
    SIGNED_SUBRESOURCES = {
        "acl", "uploads", "location", "cors", "logging", "website", "referer",
        "lifecycle", "delete", "append", "tagging", "objectMeta", "uploadId",
        "partNumber", "security-token", "position", "img", "style", "styleName",
        "replication", "replicationProgress", "replicationLocation", "cname",
        "bucketInfo", "comp", "qos", "live", "status", "vod", "startTime", "endTime",
        "symlink", "restore", "callback", "callback-var", "policy", "stat",
        "encryption", "versions", "versioning", "requestPayment", "sequential",
        "asyncFetch", "response-content-type", "response-content-language",
        "response-expires", "response-cache-control", "response-content-disposition",
        "response-content-encoding", "x-oss-process", "x-oss-traffic-limit",
    }

    def _canonical_resource(self, key: str, query: str) -> str:
        bucket = str(self.config.get("bucket") or "").strip()
        # 资源路径用**未编码**的 key
        resource = f"/{bucket}/{key}" if key else f"/{bucket}/"
        if not query:
            return resource
        pairs = []
        for part in query.split("&"):
            if not part:
                continue
            name, _, value = part.partition("=")
            if name in self.SIGNED_SUBRESOURCES or name.startswith("x-oss-"):
                pairs.append((name, urllib.parse.unquote(value)))
        if not pairs:
            return resource
        pairs.sort()
        return resource + "?" + "&".join(f"{n}={v}" for n, v in pairs)

    def _headers(self, method: str, key: str, query: str = "",
                 content_type: str = "") -> Dict[str, str]:
        ak = str(self.config.get("access_key_id") or "")
        sk = str(self.config.get("access_key_secret") or "")
        date = formatdate(usegmt=True)
        resource = self._canonical_resource(key, query)
        # 顺序固定：VERB \n Content-MD5 \n Content-Type \n Date \n Resource
        string_to_sign = f"{method}\n\n{content_type}\n{date}\n{resource}"
        signature = _b64(_hmac_sha1(sk, string_to_sign))
        headers = {"Date": date, "Authorization": f"OSS {ak}:{signature}"}
        if content_type:
            headers["Content-Type"] = content_type
        return headers

    def list(self, prefix: str = "") -> List[str]:
        query = urllib.parse.urlencode({"prefix": prefix, "max-keys": 1000})
        body = self._request("GET", "", query=query)
        return [m.decode("utf-8") for m in
                __import__("re").findall(rb"<Key>([^<]+)</Key>", body)]


class TencentCOS(_Client):
    """腾讯云 COS：q-sign-algorithm=sha1 的签名串。"""

    label = "腾讯云 COS"

    def _host(self) -> str:
        bucket = str(self.config.get("bucket") or "").strip()
        region = str(self.config.get("region") or "").strip()
        return f"{bucket}.cos.{region}.myqcloud.com"

    def _url(self, key: str = "", query: str = "") -> str:
        path = f"/{_quote(key)}" if key else "/"
        return f"https://{self._host()}{path}" + (f"?{query}" if query else "")

    def _headers(self, method: str, key: str, query: str = "",
                 content_type: str = "") -> Dict[str, str]:
        secret_id = str(self.config.get("secret_id") or "")
        secret_key = str(self.config.get("secret_key") or "")
        now = int(time.time())
        key_time = f"{now};{now + 3600}"
        sign_key = _hmac_sha1(secret_key, key_time).hex()
        path = f"/{_quote(key)}" if key else "/"
        header_list = "host"
        headers = {"Host": self._host()}
        if content_type:
            header_list = "content-type;host"
            headers["Content-Type"] = content_type
        http_string = (f"{method.lower()}\n{path}\n{query}\n"
                       f"content-type={content_type.lower()}&host={self._host()}\n")
        if not content_type:
            http_string = f"{method.lower()}\n{path}\n{query}\nhost={self._host()}\n"
        string_to_sign = f"sha1\n{key_time}\n{_sha1_hex(http_string)}\n"
        signature = _hmac_sha1(sign_key, string_to_sign).hex()
        headers["Authorization"] = (
            f"q-sign-algorithm=sha1&q-ak={secret_id}&q-sign-time={key_time}"
            f"&q-key-time={key_time}&q-header-list={header_list}"
            f"&q-url-param-list={';'.join(sorted(p.split('=')[0] for p in query.split('&') if p))}"
            f"&q-signature={signature}")
        return headers

    def list(self, prefix: str = "") -> List[str]:
        query = urllib.parse.urlencode({"prefix": prefix, "max-keys": 1000})
        body = self._request("GET", "", query=query)
        return [m.decode("utf-8") for m in
                __import__("re").findall(rb"<Key>([^<]+)</Key>", body)]


class QiniuKodo(_Client):
    """七牛云 Kodo：上传用 uploadToken，私有空间下载用签名 URL。"""

    label = "七牛云 Kodo"

    def _upload_host(self) -> str:
        return str(self.config.get("upload_host") or "upload.qiniup.com")

    def _token(self, key: str, deadline: int) -> str:
        ak = str(self.config.get("access_key") or "")
        sk = str(self.config.get("secret_key") or "")
        policy = json.dumps({"scope": f"{self.config.get('bucket')}:{key}",
                             "deadline": deadline}, separators=(",", ":"))
        return f"{ak}:{_b64url(_hmac_sha1(sk, policy))}:{_b64url(policy.encode())}"

    def _download_url(self, key: str, deadline: int) -> str:
        ak = str(self.config.get("access_key") or "")
        sk = str(self.config.get("secret_key") or "")
        domain = str(self.config.get("domain") or "").strip().lstrip("https://").split("/")[0]
        base = f"https://{domain}/{_quote(key)}"
        sign = _b64url(_hmac_sha1(sk, f"{base}?e={deadline}"))
        return f"{base}?e={deadline}&token={ak}:{sign}"

    def _url(self, key: str = "", query: str = "") -> str:
        return self._download_url(key, int(time.time()) + 3600)

    def _headers(self, method: str, key: str, query: str = "",
                 content_type: str = "") -> Dict[str, str]:
        return {}

    def put(self, key: str, data: bytes, content_type: str = "application/zip") -> None:
        boundary = "----SteamAchieveToolBoundary"
        token = self._token(key, int(time.time()) + 3600)
        parts = []
        for name, value in (("key", key), ("token", token)):
            parts.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\""
                         f"\r\n\r\n{value}\r\n".encode("utf-8"))
        parts.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\";"
                     f" filename=\"backup.zip\"\r\nContent-Type: {content_type}\r\n\r\n"
                     .encode("utf-8"))
        parts.append(data)
        parts.append(f"\r\n--{boundary}--\r\n".encode("utf-8"))
        body = b"".join(parts)
        request = urllib.request.Request(
            f"https://{self._upload_host()}/", data=body, method="POST",
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}",
                     "Content-Length": str(len(body))})
        try:
            with urllib.request.urlopen(request, timeout=_TIMEOUT * 4) as response:
                response.read()
        except urllib.error.HTTPError as exc:
            raise CloudError(f"{self.label} 上传失败：HTTP {exc.code}") from exc
        except (urllib.error.URLError, OSError, ValueError) as exc:
            raise CloudError(f"{self.label} 连不上：{type(exc).__name__}") from exc

    def get(self, key: str) -> bytes:
        try:
            with urllib.request.urlopen(self._download_url(key, int(time.time()) + 3600),
                                        timeout=_TIMEOUT) as response:
                return response.read()
        except urllib.error.HTTPError as exc:
            raise CloudError(f"{self.label} 下载失败：HTTP {exc.code}") from exc
        except (urllib.error.URLError, OSError, ValueError) as exc:
            raise CloudError(f"{self.label} 连不上：{type(exc).__name__}") from exc

    def delete(self, key: str) -> None:
        raise CloudError("七牛云删除需要管理凭证，工具里暂不支持删除远端文件")

    def list(self, prefix: str = "") -> List[str]:
        raise CloudError("七牛云列举文件需要管理凭证，工具里暂不支持")


_CLIENTS = {"aliyun": AliyunOSS, "tencent": TencentCOS, "qiniu": QiniuKodo}


def get_client(provider: str) -> _Client:
    """按 provider 建客户端；密钥从加密环境变量里读。"""
    if provider not in _CLIENTS:
        raise CloudError(f"不支持的云服务：{provider}")
    missing = describe_missing(provider)
    if missing:
        raise CloudError(f"{PROVIDERS[provider]['label']} 还没配置完整，缺：{'、'.join(missing)}")
    return _CLIENTS[provider](secure.load_secret(provider))


# --------------------------------------------------------------------------
# 高层操作（界面用这几个）
# --------------------------------------------------------------------------


def upload_backup(provider: str, game_name: str, backup_name: str,
                  folder: str) -> str:
    """把备份目录打包上传；返回远端 key。"""
    config = secure.load_secret(provider)
    prefix = str(config.get("prefix") or DEFAULT_PREFIX)
    key = cloud_key(game_name, backup_name, prefix)
    data = zip_dir(folder)
    if not data:
        raise CloudError("备份目录是空的，没法上传")
    get_client(provider).put(key, data)
    return key


def download_backup(provider: str, key: str, target_dir: str) -> int:
    """按 key 下载并解包到 target_dir，返回文件数。"""
    data = get_client(provider).get(key)
    if not data:
        raise CloudError("远端文件是空的")
    return unzip_into(data, target_dir)


def list_backups(provider: str, game_name: str) -> List[str]:
    """列出某个游戏在云端的备份 key（七牛不支持列举）。"""
    config = secure.load_secret(provider)
    prefix = str(config.get("prefix") or DEFAULT_PREFIX).strip("/")
    safe_game = "".join("_" if ch in '\\/:*?"<>|' else ch for ch in (game_name or ""))
    return get_client(provider).list(f"{prefix}/{safe_game}/")


def delete_backup(provider: str, key: str) -> None:
    get_client(provider).delete(key)
