"""S3 兼容对象存储的最小客户端（异地备份用，docs/OFFSITE_BACKUP.md）：只用标准库，AWS Signature V4 签名。

阿里云 OSS、腾讯云 COS、华为云 OBS、MinIO 和 AWS S3 都认这套接口。只做备份要的五件事：上传文件、下载到文件、
列出前缀下的对象、取对象信息、删除。

- 上传前先读一遍文件算 SHA-256 放进签名（``x-amz-content-sha256``），服务端能核对内容；然后流式上传，不整份读进内存。
  单个对象最大 5 GiB（S3 单次上传的上限），更大的报错，不悄悄截断。
- 默认只认 https；本机回环地址可以用 http（测试、同机 MinIO），其它 http 要显式放行。
- 报错只带状态码和存储返回的错误代码，不带签名、密钥或响应正文。
"""
from __future__ import annotations

import hashlib
import hmac
import http.client
import ipaddress
import os
import xml.etree.ElementTree as ElementTree
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Tuple
from urllib.parse import quote, urlsplit

EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()
MAX_OBJECT = 5 * 1024 ** 3
_TIMEOUT = 60
_COPY = 1024 * 1024


class S3Error(RuntimeError):
    """存储拒绝了请求或连不上；消息给人看，不含密钥。"""

    def __init__(self, message: str, *, status: int = 0, code: str = "") -> None:
        super().__init__(message)
        self.status, self.code = status, code


@dataclass(frozen=True)
class S3Object:
    key: str
    size: int
    modified: str


def _hmac(key: bytes, text: str) -> bytes:
    return hmac.new(key, text.encode("utf-8"), hashlib.sha256).digest()


def _encode(value: str, *, slash: bool = False) -> str:
    return quote(value, safe="-_.~/" if slash else "-_.~")


def signature_v4(*, method: str, host: str, path: str, query: Dict[str, str], headers: Dict[str, str],
                 payload_hash: str, access_key: str, secret_key: str, region: str, now: datetime,
                 service: str = "s3") -> Dict[str, str]:
    """签好的请求头（含 ``Authorization``）。``headers`` 里的都签进去；``host``、日期和内容摘要这里补。"""
    stamp = now.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    day = stamp[:8]
    signed = {key.lower(): " ".join(str(value).split()) for key, value in headers.items()}
    signed.update({"host": host, "x-amz-content-sha256": payload_hash, "x-amz-date": stamp})
    names = sorted(signed)
    canonical = "\n".join([
        method, _encode(path, slash=True),
        "&".join(f"{_encode(k)}={_encode(v)}" for k, v in sorted(query.items())),
        "".join(f"{name}:{signed[name]}\n" for name in names), ";".join(names), payload_hash])
    scope = f"{day}/{region}/{service}/aws4_request"
    to_sign = "\n".join(["AWS4-HMAC-SHA256", stamp, scope, hashlib.sha256(canonical.encode("utf-8")).hexdigest()])
    key = _hmac(_hmac(_hmac(_hmac(f"AWS4{secret_key}".encode("utf-8"), day), region), service), "aws4_request")
    signature = hmac.new(key, to_sign.encode("utf-8"), hashlib.sha256).hexdigest()
    out = {name: signed[name] for name in names}
    out["authorization"] = (f"AWS4-HMAC-SHA256 Credential={access_key}/{scope}, "
                            f"SignedHeaders={';'.join(names)}, Signature={signature}")
    return out


def _loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while block := handle.read(_COPY):
            digest.update(block)
    return digest.hexdigest()


class S3:
    def __init__(self, *, endpoint: str, bucket: str, region: str, access_key: str, secret_key: str,
                 path_style: bool = False, allow_http: bool = False) -> None:
        parts = urlsplit(endpoint.strip())
        if parts.scheme not in {"https", "http"} or not parts.hostname or parts.path.strip("/"):
            raise S3Error("存储地址要写成 https://主机名，不带路径")
        if parts.scheme == "http" and not (allow_http or _loopback(parts.hostname)):
            raise S3Error("存储地址要用 https；内网确实只有 http 时另外放行")
        if not bucket or "/" in bucket or not region or not access_key or not secret_key:
            raise S3Error("存储桶、区域和访问密钥都要配")
        self._https = parts.scheme == "https"
        self._server = parts.hostname
        self._port = parts.port
        self._bucket = bucket
        self._region = region
        self._access = access_key
        self._secret = secret_key
        self._path_style = path_style

    def _host(self) -> str:
        base = self._server if self._path_style else f"{self._bucket}.{self._server}"
        return f"{base}:{self._port}" if self._port else base

    def _path(self, key: str = "") -> str:
        return f"/{self._bucket}/{key}" if self._path_style else f"/{key}"

    def _connection(self) -> http.client.HTTPConnection:
        host = self._server if self._path_style else f"{self._bucket}.{self._server}"
        kind = http.client.HTTPSConnection if self._https else http.client.HTTPConnection
        return kind(host, self._port, timeout=_TIMEOUT)

    def _request(self, method: str, key: str = "", *, query: Optional[Dict[str, str]] = None,
                 body=None, length: int = 0, payload_hash: str = EMPTY_SHA256,
                 ok: Tuple[int, ...] = (200,)) -> Tuple[http.client.HTTPConnection, http.client.HTTPResponse]:
        query = query or {}
        extra = {"content-length": str(length)} if method == "PUT" else {}
        headers = signature_v4(method=method, host=self._host(), path=self._path(key), query=query,
                               headers=extra, payload_hash=payload_hash, access_key=self._access,
                               secret_key=self._secret, region=self._region, now=datetime.now(timezone.utc))
        target = _encode(self._path(key), slash=True)
        if query:
            target += "?" + "&".join(f"{_encode(k)}={_encode(v)}" for k, v in sorted(query.items()))
        connection = self._connection()
        try:
            connection.request(method, target, body=body, headers=headers)
            response = connection.getresponse()
        except (OSError, http.client.HTTPException) as error:
            connection.close()
            raise S3Error(f"连不上存储：{type(error).__name__}") from error
        if response.status not in ok:
            code = _error_code(response.read(64 * 1024))
            connection.close()
            raise S3Error(f"存储拒绝了 {method}：HTTP {response.status} {code}".strip(),
                          status=response.status, code=code)
        return connection, response

    def put_file(self, key: str, path: Path, *, sha256: Optional[str] = None) -> str:
        """上传，返回内容的 SHA-256。"""
        size = path.stat().st_size
        if size > MAX_OBJECT:
            raise S3Error("备份超过 5 GiB，单次上传传不了")
        digest = sha256 or file_sha256(path)
        with path.open("rb") as handle:
            connection, response = self._request("PUT", key, body=handle, length=size, payload_hash=digest)
            response.read()
            connection.close()
        return digest

    def get_to_file(self, key: str, path: Path) -> str:
        """下载到 path，返回内容的 SHA-256。"""
        connection, response = self._request("GET", key)
        digest = hashlib.sha256()
        try:
            with path.open("wb") as out:
                while block := response.read(_COPY):
                    digest.update(block)
                    out.write(block)
        except (OSError, http.client.HTTPException) as error:
            raise S3Error(f"下载中断：{type(error).__name__}") from error
        finally:
            connection.close()
        return digest.hexdigest()

    def head(self, key: str) -> Optional[int]:
        """对象有多大；不存在返回 None。"""
        try:
            connection, response = self._request("HEAD", key)
        except S3Error as error:
            if error.status == 404:
                return None
            raise
        size = int(response.getheader("content-length") or 0)
        connection.close()
        return size

    def delete(self, key: str) -> None:
        connection, response = self._request("DELETE", key, ok=(200, 204))
        response.read()
        connection.close()

    def list(self, prefix: str) -> List[S3Object]:
        return list(self._iter(prefix))

    def _iter(self, prefix: str) -> Iterator[S3Object]:
        token = ""
        for _page in range(1000):
            query = {"list-type": "2", "prefix": prefix}
            if token:
                query["continuation-token"] = token
            connection, response = self._request("GET", "", query=query)
            body = response.read(16 * 1024 * 1024)
            connection.close()
            try:
                root = ElementTree.fromstring(body)
            except ElementTree.ParseError as error:
                raise S3Error("存储返回的列表读不懂") from error
            for item in root.iter():
                if _local(item.tag) != "Contents":
                    continue
                fields = {_local(child.tag): (child.text or "") for child in item}
                yield S3Object(key=fields.get("Key", ""), size=int(fields.get("Size") or 0),
                               modified=fields.get("LastModified", ""))
            truncated = next((child.text for child in root if _local(child.tag) == "IsTruncated"), "false")
            token = next((child.text or "" for child in root if _local(child.tag) == "NextContinuationToken"), "")
            if truncated != "true" or not token:
                return
        raise S3Error("列表太长了")


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _error_code(body: bytes) -> str:
    try:
        root = ElementTree.fromstring(body)
    except ElementTree.ParseError:
        return ""
    code = next((child.text or "" for child in root if _local(child.tag) == "Code"), "")
    return code[:60] if code.replace("_", "").isalnum() else ""


def from_env() -> Optional[S3]:
    """按环境变量配好的存储；没开或没配全返回 None。见 docs/OFFSITE_BACKUP.md。"""
    if os.getenv("VORTOONE_BACKUP_OFFSITE", "").strip().lower() in {"0", "off", "false", "no"}:
        return None
    endpoint = os.getenv("VORTOONE_BACKUP_S3_ENDPOINT", "").strip()
    if not endpoint:
        return None
    return S3(endpoint=endpoint, bucket=os.getenv("VORTOONE_BACKUP_S3_BUCKET", "").strip(),
              region=os.getenv("VORTOONE_BACKUP_S3_REGION", "").strip(),
              access_key=os.getenv("VORTOONE_BACKUP_S3_ACCESS_KEY_ID", "").strip(),
              secret_key=os.getenv("VORTOONE_BACKUP_S3_SECRET_ACCESS_KEY", "").strip(),
              path_style=os.getenv("VORTOONE_BACKUP_S3_PATH_STYLE", "").strip() in {"1", "true", "yes"},
              allow_http=os.getenv("VORTOONE_BACKUP_S3_ALLOW_HTTP", "").strip() in {"1", "true", "yes"})
