"""成员的账号：邮箱加密码、登录会话、重置密码的链接（本地部署这一套）。

账号和「在这个空间里的成员身份」是两层：账号证明「我是这个邮箱的人」，成员身份在登记处
（``registry.py``），由账号的 ``member`` 指过去。本地部署时两者一对一；以后云端一个账号进多个
空间时，改的是这条指向，不是账号本身。

- 密码只存加盐的 scrypt 结果；会话令牌和重置令牌只存摘要，文件泄露也换不回能用的凭据。
- 所有者不在这里：所有者用主人令牌。这里的任何凭据都换不到所有者身份。
- 邮箱只当登录名，不验证、不发信。忘了密码由管得了这个成员的人生成一次性重置链接。
- 同一个邮箱连续输错密码会被暂时锁住（进程内计数，重启清零）。
"""
from __future__ import annotations

import hashlib
import json
import secrets
import threading
import time
import uuid
from collections import defaultdict
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from itertools import chain
from typing import Any, Dict, Iterable, Iterator, List, Optional, Tuple

from src.utils import parsed_cache
from src.utils.state_dir import state_dir
from src.workflow.members.registry import login_name

_FILE = "accounts.json"
_MAX_BYTES = 2 * 1024 * 1024
_LOCK = threading.RLock()
_SCRYPT = {"n": 2 ** 14, "r": 8, "p": 1}
PASSWORD_MIN, PASSWORD_MAX = 8, 128
SESSION_DAYS, RESET_HOURS = 30, 24
PASSWORD_REAUTH = timedelta(minutes=10)
DELETION_DAYS = 7          # 成员注销自己的账号：7 天后才真正移出，之前可以恢复
EMAIL_LINK = timedelta(hours=24)   # 改登录邮箱：发到新邮箱的确认链接多久有效
EMAIL_UNDO = timedelta(days=7)     # 改好以后，旧邮箱收到的「不是我改的」多久有效
MAX_ACCOUNTS, MAX_SESSIONS_EACH = 1000, 10
LOCK_AFTER, LOCK_SECONDS = 5, 15 * 60

# 邮箱 → (连续失败次数, 最近一次失败的时刻)。只在进程内；条数有上限，满了先清过期的。
_FAILURES: Dict[str, Tuple[int, float]] = {}
_FAILURES_MAX = 2000
# 登录入口不用先登录就能打，每次核对都要算一遍 scrypt：整个服务每分钟的失败次数也封顶，
# 免得有人换着邮箱把机器算满。代价是被打的时候别人也暂时登不上（已登录的不受影响）。
ALL_FAILURES_PER_MINUTE = 120
_RECENT = {"since": 0.0, "count": 0}


class Damaged(ValueError):
    """账号文件读不出来。停下，不当成「没有账号」。"""


class WrongCredentials(PermissionError):
    """邮箱或密码不对（不区分是哪个，免得被拿来探测谁有账号）。"""


class Locked(PermissionError):
    """输错太多次，暂时不能再试。"""


class EmailHeld(RuntimeError):
    """新邮箱已经是别的账号的登录名。"""


class LinkGone(RuntimeError):
    """确认或撤回的链接失效了（用过、过期、或者又改过）。"""


class NotRestorable(RuntimeError):
    """注销已经到期，回不来了。"""


class ReauthenticationRequired(PermissionError):
    """This session does not provide the required current password proof."""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds")


def _digest(token: str) -> str:
    return hashlib.sha256(str(token or "").encode("utf-8", "surrogatepass")).hexdigest()


def _hash(password: str, salt: bytes) -> str:
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, dklen=32, **_SCRYPT).hex()


def _password(value: Any) -> str:
    if not isinstance(value, str) or not PASSWORD_MIN <= len(value) <= PASSWORD_MAX:
        raise ValueError(f"密码要 {PASSWORD_MIN} 到 {PASSWORD_MAX} 个字符")
    return value


def _sealed(password: str) -> Dict[str, str]:
    salt = secrets.token_bytes(16)
    return {"salt": salt.hex(), "hash": _hash(password, salt)}


# 没有这个邮箱时也照样算一次，耗时和「有账号但密码错」一样，从响应快慢看不出谁有账号
_DECOY = _sealed(secrets.token_urlsafe(16))


def _matches(sealed: Dict[str, Any], password: str) -> bool:
    try:
        expected = _hash(password, bytes.fromhex(str(sealed.get("salt") or "")))
    except ValueError:
        return False
    return secrets.compare_digest(expected, str(sealed.get("hash") or ""))


EXTERNAL_ONLY = "external_only"


def _local_password(account: Optional[Dict[str, Any]]) -> Optional[Dict[str, str]]:
    # Legacy accounts have no mode. Unbinding a relay identity must never enable password access.
    if not account or account.get("auth_mode") == EXTERNAL_ONLY:
        return None
    return account.get("password")


@dataclass(frozen=True)
class OidcIdentityScope:
    """Evidence for bindings written before accounts stored their authentication source."""

    provisioned: set[tuple[str, str, str]]
    providers: set[str]
    platforms: set[str]

    def includes(self, account_id: str, account: Dict[str, Any], issuer: str, has_sso_session: bool) -> bool:
        if not account.get("member"):
            return False
        source = account.get("external_identity_source")
        if source is not None:
            return source == "oidc"
        if account.get("auth_mode") == EXTERNAL_ONLY:
            # Relay accounts are also external-only, but are created through an ordinary invitation.
            return (account.get("member"), account_id, issuer[:120]) in self.provisioned
        # Legacy password accounts have no invitation marker for later email-based SSO links.
        return issuer not in self.platforms and (has_sso_session or issuer in self.providers)


class MemberAccounts:
    def __init__(self, root: str):
        self.root = str(root)
        self.directory = state_dir(root) / "members"

    # ── 存取 ──────────────────────────────────────────────────────────────────

    def _load(self) -> Dict[str, Any]:
        path = self.directory / _FILE
        if self.directory.is_symlink():
            raise Damaged("成员登记目录不能是符号链接")
        if not path.exists():
            return {"version": 1, "accounts": {}, "sessions": {}}
        if path.is_symlink() or path.stat().st_size > _MAX_BYTES:
            raise Damaged("账号文件无效或过大")
        # 内容和上次一样就不再解析（每个请求校验会话都要读一遍）；每次拿到的都是新副本
        return parsed_cache.load(path, MemberAccounts._parse)

    @staticmethod
    def _parse(raw: bytes) -> Dict[str, Any]:
        try:
            value = json.loads(raw.decode("utf-8"))
        except (UnicodeError, ValueError) as error:
            raise Damaged("账号文件损坏") from error
        if not isinstance(value, dict) or value.get("version") != 1 \
                or not isinstance(value.get("accounts"), dict) or not isinstance(value.get("sessions"), dict):
            raise Damaged("账号文件结构无效")
        return value

    def _save(self, state: Dict[str, Any]) -> None:
        if self.directory.is_symlink():
            raise Damaged("成员登记目录不能是符号链接")
        self.directory.mkdir(parents=True, exist_ok=True)
        path = self.directory / _FILE
        if path.is_symlink():
            raise Damaged("账号文件不能是符号链接")
        encoded = json.dumps(state, ensure_ascii=False, indent=2) + "\n"
        if len(encoded.encode("utf-8")) > _MAX_BYTES:
            raise ValueError("账号文件过大，未写入")
        temporary = self.directory / f".{_FILE}.{uuid.uuid4().hex}.tmp"
        try:
            temporary.write_text(encoded, encoding="utf-8")
            temporary.chmod(0o600)
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)

    @contextmanager
    def _lock_state(self) -> Iterator[None]:
        with _LOCK:
            try:
                import fcntl
            except ImportError:
                yield
                return
            self.directory.mkdir(parents=True, exist_ok=True)
            with (self.directory / ".accounts.lock").open("a+") as handle:
                fcntl.flock(handle, fcntl.LOCK_EX)
                yield

    @contextmanager
    def _change(self) -> Iterator[Dict[str, Any]]:
        with self._lock_state():
            state = self._load()
            yield state
            self._save(state)

    @staticmethod
    def _by_email(state: Dict[str, Any], email: str) -> Optional[str]:
        return next((key for key, item in state["accounts"].items() if item.get("email") == email), None)

    @staticmethod
    def _end_sessions(state: Dict[str, Any], account_id: str, *, keep: str = "") -> None:
        for key in [key for key, item in state["sessions"].items()
                    if item.get("account") == account_id and key != keep]:
            del state["sessions"][key]

    # ── 账号 ──────────────────────────────────────────────────────────────────

    def exists(self, email: str) -> bool:
        with _LOCK:
            return self._by_email(self._load(), login_name(email)) is not None

    def create(self, email: str, name: str, password: str, *, now: Optional[datetime] = None) -> str:
        """新建账号，返回账号 id。能不能建（有没有有效的邀请）由入口先查好，这里不管。"""
        account_id, _session = self._register(email, name, password, now=now, activate=False)
        return account_id

    def create_external_only(self, email: str, name: str, issuer: str, subject: str, *,
                             oidc: bool = False) -> str:
        """Atomically reserve an external identity, without a password or local activation session."""
        address = login_name(email)
        label = name.strip() if isinstance(name, str) else ""
        if not 1 <= len(label) <= 64 or any(ord(ch) < 32 or ord(ch) == 127 for ch in label):
            raise ValueError("名字不能为空，最长 64 个字")
        issuer, subject = self._clean_external_identity(issuer, subject)
        with self._change() as state:
            if self._by_email(state, address) is not None:
                raise ValueError("这个邮箱已经有账号了")
            if len(state["accounts"]) >= MAX_ACCOUNTS:
                raise ValueError("账号数已到上限")
            self._check_available(state, issuer, subject)
            account_id = f"a_{uuid.uuid4().hex[:12]}"
            state["accounts"][account_id] = {
                "email": address, "name": label, "member": "", "created": _iso(_now()),
                "auth_mode": EXTERNAL_ONLY, "external_identity": {"issuer": issuer, "subject": subject},
                **({"external_identity_source": "oidc"} if oidc else {}),
            }
            return account_id

    def create_with_activation_session(self, email: str, name: str, password: str) -> Tuple[str, str]:
        """Create an invited account and its non-reauthenticated activation session together."""
        return self._register(email, name, password, now=None, activate=True)

    def _register(self, email: str, name: str, password: str, *, now: Optional[datetime],
                  activate: bool) -> Tuple[str, str]:
        address, secret = login_name(email), _password(password)
        label = name.strip() if isinstance(name, str) else ""
        if not 1 <= len(label) <= 64 or any(ord(ch) < 32 or ord(ch) == 127 for ch in label):
            raise ValueError("名字不能为空，最长 64 个字")
        if label == secret:
            raise ValueError("密码不能和名字一样")
        with self._change() as state:
            if self._by_email(state, address) is not None:
                raise ValueError("这个邮箱已经有账号了")
            if len(state["accounts"]) >= MAX_ACCOUNTS:
                raise ValueError("账号数已到上限")
            account_id = f"a_{uuid.uuid4().hex[:12]}"
            moment = now or _now()
            state["accounts"][account_id] = {"email": address, "name": label, "password": _sealed(secret),
                                             "member": "", "created": _iso(moment)}
            activation = self._issue_session(state, account_id, moment) if activate else ""
            return account_id, activation

    @staticmethod
    def seal(password: str) -> Dict[str, str]:
        """先把密码封成摘要（凭邀请链接申请时）：原文不落盘，批准时用 create_sealed 建账号。"""
        return _sealed(_password(password))

    def create_sealed(self, email: str, name: str, sealed: Dict[str, str], *,
                      account_id: str, member_id: str) -> None:
        """为获批申请准备账号。成员登记写入失败后，重试可复用同一账号和成员 ID。"""
        address = login_name(email)
        label = name.strip() if isinstance(name, str) else ""
        if not 1 <= len(label) <= 64 or any(ord(ch) < 32 or ord(ch) == 127 for ch in label):
            raise ValueError("名字不能为空，最长 64 个字")
        if not isinstance(sealed, dict) or set(sealed) != {"salt", "hash"}:
            raise ValueError("密码摘要无效")
        with self._change() as state:
            prepared = state["accounts"].get(account_id)
            if prepared is not None:
                if (not _local_password(prepared) or prepared.get("email") != address
                        or prepared.get("member") != member_id):
                    raise ValueError("申请的账号标识与已有账号冲突")
                return
            if self._by_email(state, address) is not None:
                raise ValueError("这个邮箱已经有账号了")
            if len(state["accounts"]) >= MAX_ACCOUNTS:
                raise ValueError("账号数已到上限")
            state["accounts"][account_id] = {"email": address, "name": label, "password": dict(sealed),
                                             "member": member_id, "created": _iso(_now())}

    def mint_for_claim(self, account_id: str) -> str:
        """邀请链接的申请被批准后，申请页凭 key 换一次性登录（5 分钟，只能用一次）。"""
        from src.workflow.members.one_time import PENDING

        with _LOCK:
            account = self._load()["accounts"].get(str(account_id))
            if account is None:
                raise LookupError("没有这个账号")
            token, _seconds = PENDING.mint("account:" + str(account_id),
                                           generation=self._password_generation(account))
            return token

    def account_with_email(self, email: str) -> Optional[str]:
        """这个邮箱的账号 id（找回密码用；调用方不能把有没有告诉对方）。"""
        try:
            address = login_name(email)
        except ValueError:
            return None
        with _LOCK:
            return self._by_email(self._load(), address)

    def has_email(self, email: str) -> bool:
        """这个邮箱有没有成员账号（所有者认领时用：所有者的邮箱不能和成员的重）。"""
        try:
            address = login_name(email)
        except ValueError:
            return False
        with _LOCK:
            return self._by_email(self._load(), address) is not None

    def get(self, account_id: str) -> Optional[Dict[str, Any]]:
        """账号的公开部分（没有密码）。"""
        with _LOCK:
            account = self._load()["accounts"].get(str(account_id))
        if account is None:
            return None
        # Mobile directory and push use the public binding. Relay grants are private to the paired device.
        relay_only = account.get("auth_mode") == EXTERNAL_ONLY
        ext = None if relay_only else account.get("external_identity")
        return {
            **({"auth_mode": EXTERNAL_ONLY} if relay_only else {}),
            "id": str(account_id),
            "email": account["email"],
            "name": account["name"],
            "member": str(account.get("member") or ""),
            "created": str(account.get("created") or ""),
            "external_identity": (
                {"issuer": str(ext["issuer"]), "subject": str(ext["subject"])}
                if isinstance(ext, dict) and ext.get("issuer") and ext.get("subject")
                else None
            ),
        }

    def bind_member(self, account_id: str, member_id: str) -> None:
        """账号接受邀请后，记下它在这个空间里是哪个成员。"""
        with self._change() as state:
            account = state["accounts"].get(str(account_id))
            if account is None:
                raise LookupError("没有这个账号")
            if account.get("auth_mode") == EXTERNAL_ONLY and account.get("member") not in ("", str(member_id)):
                raise ValueError("不能替换中继成员")
            if any(other is not account and other.get("member") == str(member_id)
                   and EXTERNAL_ONLY in (account.get("auth_mode"), other.get("auth_mode"))
                   for other in state["accounts"].values()):
                raise ValueError("成员已关联其他账号")
            account["member"] = str(member_id)

    @staticmethod
    def _clean_external_identity(issuer: str, subject: str) -> Tuple[str, str]:
        clean_issuer = str(issuer or "").strip().rstrip("/")
        clean_subject = str(subject or "").strip()
        if not 1 <= len(clean_issuer) <= 256 or any(ord(ch) < 32 or ord(ch) == 127 for ch in clean_issuer):
            raise ValueError("平台签发方无效")
        if not 1 <= len(clean_subject) <= 256 or any(ord(ch) < 32 or ord(ch) == 127 for ch in clean_subject):
            raise ValueError("平台账号标识无效")
        return clean_issuer, clean_subject

    @staticmethod
    def _check_available(state: Dict[str, Any], issuer: str, subject: str, *, exclude: str = "") -> None:
        for key, item in state["accounts"].items():
            ext = item.get("external_identity") or item.get("revoked_external_identity")
            if (key != exclude and isinstance(ext, dict)
                    and ext.get("issuer") == issuer and ext.get("subject") == subject):
                raise ValueError("该平台账号已绑定到其他成员")

    @staticmethod
    def _end_external_sessions(state: Dict[str, Any], account_id: str) -> None:
        # Removing the rows prevents a later re-bind from reviving old browser or desktop sessions.
        for key, item in list(state["sessions"].items()):
            if item.get("account") == account_id and "external_auth" in item:
                del state["sessions"][key]

    def bind_external_identity(
        self, member_id: str, issuer: str, subject: str, *, verified_email: Optional[str] = None,
    ) -> Dict[str, Any]:
        """将成员账号绑定到统一平台身份（ADR-036）。同一平台身份在本空间内只能绑定一个成员。"""
        clean_issuer, clean_subject = self._clean_external_identity(issuer, subject)
        target = str(member_id or "").strip()
        if not target:
            raise ValueError("成员编号不能为空")
        with self._change() as state:
            account_id = next(
                (key for key, item in state["accounts"].items() if item.get("member") == target),
                None,
            )
            if account_id is None:
                raise LookupError("没有这个成员账号")
            account = state["accounts"][account_id]
            identity = {"issuer": clean_issuer, "subject": clean_subject}
            if account.get("auth_mode") == EXTERNAL_ONLY:
                raise ValueError("中继成员不能重新绑定平台身份")
            if verified_email is not None:
                # Email-based SSO can claim an empty slot only. Recheck under the same file lock.
                if account.get("email") != login_name(verified_email):
                    raise ValueError("成员邮箱已变更")
                if account.get("external_identity") not in (None, identity):
                    raise ValueError("成员已有其他平台身份")
            self._check_available(state, clean_issuer, clean_subject, exclude=account_id)
            if account.get("external_identity") != identity:
                self._end_external_sessions(state, account_id)
                account["external_identity_source"] = "oidc" if verified_email is not None else "platform"
            account["external_identity"] = identity
            return {
                "id": account_id,
                "email": account["email"],
                "name": account["name"],
                "member": str(account.get("member") or ""),
                "created": str(account.get("created") or ""),
                "external_identity": {"issuer": clean_issuer, "subject": clean_subject},
            }

    def unbind_external_identity(self, member_id: str) -> bool:
        """解除绑定。普通成员保留原密码，中继成员停用且不释放身份给其他人。"""
        target = str(member_id or "").strip()
        if not target:
            return False
        with self._change() as state:
            account_id = next(
                (key for key, item in state["accounts"].items() if item.get("member") == target),
                None,
            )
            if account_id is None:
                return False
            return self._unbind_external_identity(state, account_id)

    def _unbind_external_identity(self, state: Dict[str, Any], account_id: str) -> bool:
        account = state["accounts"][account_id]
        previous = account.pop("external_identity", None)
        self._end_external_sessions(state, account_id)
        if previous is not None and account.get("auth_mode") == EXTERNAL_ONLY:
            account["revoked_external_identity"] = previous
            account.pop("reset", None)
            self._end_sessions(state, account_id)
        elif previous is not None:
            account.pop("external_identity_source", None)
        return previous is not None

    def unbind_oidc_identity(self, member_id: str, scope: OidcIdentityScope) -> Optional[Dict[str, Any]]:
        """Read the current binding, count its sessions and revoke it under one account-file lock."""
        with self._lock_state():
            state = self._load()
            for account_id, item in state["accounts"].items():
                if not isinstance(item, dict) or item.get("member") != member_id:
                    continue
                sessions = (sess for sess in state["sessions"].values()
                            if isinstance(sess, dict) and sess.get("account") == account_id)
                row = self._identity_row(account_id, item, sessions, _iso(_now()), scope)
                if row is None or row["status"] != "active":
                    continue
                self._unbind_external_identity(state, account_id)
                self._save(state)
                return row
            return None

    @staticmethod
    def _identity_row(account_id: str, item: Dict[str, Any], sessions: Iterable[Dict[str, Any]],
                      stamp: str, scope: Optional[OidcIdentityScope]) -> Optional[Dict[str, Any]]:
        if not isinstance(item, dict):
            return None
        active = item.get("external_identity")
        ext = active or item.get("revoked_external_identity")
        if not isinstance(ext, dict) or not ext.get("issuer") or not ext.get("subject"):
            return None
        matching = [sess for sess in sessions if active and sess.get("external_auth") == active]
        issuer = str(ext["issuer"])
        if scope is not None and not scope.includes(account_id, item, issuer, bool(matching)):
            return None
        return {
            "accountId": account_id,
            "memberId": str(item.get("member") or ""),
            "email": str(item.get("email") or ""),
            "name": str(item.get("name") or ""),
            "authMode": EXTERNAL_ONLY if item.get("auth_mode") == EXTERNAL_ONLY else "hybrid",
            "issuer": issuer,
            "subject": str(ext["subject"]),
            "status": "active" if active else "revoked",
            "activeExternalSessions": sum(str(sess.get("expires") or "") > stamp for sess in matching),
            "created": str(item.get("created") or ""),
        }

    def list_external_identities(self, *, now: Optional[datetime] = None,
                                 oidc_scope: Optional[OidcIdentityScope] = None) -> List[Dict[str, Any]]:
        """Return governance metadata only, optionally restricted to enterprise SSO bindings."""
        stamp = _iso(now or _now())
        with _LOCK:
            state = self._load()
        by_account: dict[str, list[Dict[str, Any]]] = defaultdict(list)
        for session in state["sessions"].values():
            if isinstance(session, dict) and session.get("external_auth"):
                by_account[str(session.get("account"))].append(session)
        rows = []
        for account_id, item in state["accounts"].items():
            row = self._identity_row(account_id, item, by_account.get(account_id, ()), stamp, oidc_scope)
            if row is not None:
                rows.append(row)
        rows.sort(key=lambda r: (0 if r["status"] == "active" else 1, r["email"]))
        return rows

    def find_by_external_identity(self, issuer: str, subject: str, *,
                                  include_reserved: bool = False,
                                  candidate_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """按统一平台身份查成员。仅在拒绝其他登录通道时包含已撤销和待绑定的中继身份。"""
        try:
            clean_issuer, clean_subject = self._clean_external_identity(issuer, subject)
        except ValueError:
            return None
        with _LOCK:
            accounts = self._load()["accounts"]
            # An OIDC index hit changes only the lookup order. Every candidate must still pass
            # the same checks against the current JSON. Mobile/reserved lookups keep their order.
            first = ((candidate_id, accounts[candidate_id]),) if (
                candidate_id and not include_reserved and candidate_id in accounts
            ) else ()
            for account_id, item in chain(first, accounts.items()):
                reserved = include_reserved and item.get("auth_mode") == EXTERNAL_ONLY
                ext = item.get("external_identity")
                if reserved and not ext:
                    ext = item.get("revoked_external_identity")
                if (
                    isinstance(ext, dict)
                    and ext.get("issuer") == clean_issuer
                    and ext.get("subject") == clean_subject
                    and (item.get("member") or reserved)
                ):
                    return {
                        "id": str(account_id),
                        **({"auth_mode": EXTERNAL_ONLY} if item.get("auth_mode") == EXTERNAL_ONLY else {}),
                        "email": item["email"],
                        "name": item["name"],
                        "member": str(item["member"]),
                        "created": str(item.get("created") or ""),
                        "external_identity": {"issuer": clean_issuer, "subject": clean_subject},
                    }
        return None

    def account_of(self, member_id: str) -> Optional[str]:
        with _LOCK:
            return next((key for key, item in self._load()["accounts"].items()
                         if member_id and item.get("member") == str(member_id)), None)

    def remove_member(self, member_id: str) -> None:
        """成员被移出空间：他的账号和所有会话一并删掉。本地部署账号只属于这一个空间。"""
        with self._change() as state:
            for account_id in [key for key, item in state["accounts"].items()
                               if member_id and item.get("member") == str(member_id)]:
                self._end_sessions(state, account_id)
                del state["accounts"][account_id]

    # ── 登录与会话 ────────────────────────────────────────────────────────────

    @staticmethod
    def _locked(address: str, clock: float) -> bool:
        count, last = _FAILURES.get(address, (0, 0.0))
        if count and clock - last >= LOCK_SECONDS:
            _FAILURES.pop(address, None)
            return False
        return count >= LOCK_AFTER

    @staticmethod
    def _failed(address: str, clock: float) -> None:
        if len(_FAILURES) >= _FAILURES_MAX:
            for key in [key for key, (_count, last) in _FAILURES.items() if clock - last >= LOCK_SECONDS]:
                del _FAILURES[key]
            if len(_FAILURES) >= _FAILURES_MAX:       # 仍然满：丢掉最早的一半，不让计数表无限长
                for key in sorted(_FAILURES, key=lambda item: _FAILURES[item][1])[:_FAILURES_MAX // 2]:
                    del _FAILURES[key]
        _FAILURES[address] = (_FAILURES.get(address, (0, 0.0))[0] + 1, clock)

    def sign_in(self, email: str, password: str, *, now: Optional[datetime] = None,
                clock: Optional[float] = None) -> Tuple[str, str]:
        """核对邮箱和密码，开一个会话，返回（账号 id，会话令牌）。令牌只在这里出现一次。"""
        tick = time.monotonic() if clock is None else clock
        try:
            address = login_name(email)
        except ValueError:
            raise WrongCredentials("邮箱或密码不对") from None
        if tick - _RECENT["since"] >= 60:
            _RECENT.update(since=tick, count=0)
        if self._locked(address, tick) or _RECENT["count"] >= ALL_FAILURES_PER_MINUTE:
            raise Locked("输错次数太多，请过一会儿再试")
        secret = password if isinstance(password, str) and len(password) <= PASSWORD_MAX else ""
        with _LOCK:
            state = self._load()
        account_id = self._by_email(state, address)
        sealed = _local_password(state["accounts"].get(account_id))
        if not (_matches(sealed or _DECOY, secret) and sealed and account_id):
            self._failed(address, tick)
            _RECENT["count"] += 1
            raise WrongCredentials("邮箱或密码不对")
        with self._change() as state:
            # A reset or replacement can finish while scrypt is running.
            current = state["accounts"].get(account_id)
            if (current is None or current.get("email") != address or _local_password(current) != sealed
                    or self._past_due(current, now or _now())):
                raise WrongCredentials("邮箱或密码不对")
            token = self._issue_session(state, account_id, now or _now(), password_verified=True)
        _FAILURES.pop(address, None)
        return account_id, token

    @staticmethod
    def _public_account(account_id: str, account: Dict[str, Any]) -> Dict[str, Any]:
        found = {"id": account_id, "email": account["email"], "name": account["name"],
                 "member": str(account.get("member") or "")}
        deletion = account.get("deletion")
        if isinstance(deletion, dict):
            found["deletion"] = {"dueAt": str(deletion["due"]), "requestedAt": str(deletion["requested"])}
        return found

    @classmethod
    def _issue_session(cls, state: Dict[str, Any], account_id: str, moment: datetime,
                       *, password_verified: bool = False,
                       external_auth: Optional[Dict[str, str]] = None) -> str:
        if external_auth is None and not _local_password(state["accounts"].get(str(account_id))):
            raise LookupError("没有这个账号")
        cls._drop_expired(state, moment)
        mine = sorted((item.get("created") or "", key) for key, item in state["sessions"].items()
                      if item.get("account") == account_id)
        for _created, key in mine[:max(0, len(mine) - MAX_SESSIONS_EACH + 1)]:   # 太多设备：最早的先退出
            del state["sessions"][key]
        token = secrets.token_urlsafe(32)
        session: Dict[str, Any] = {"account": str(account_id), "created": _iso(moment),
                                   "expires": _iso(moment + timedelta(days=SESSION_DAYS))}
        if external_auth is not None:
            session["external_auth"] = dict(external_auth)
        elif password_verified:
            session["password_verified"] = True
        state["sessions"][_digest(token)] = session
        return token

    def open_session(self, account_id: str, *, now: Optional[datetime] = None) -> str:
        with self._change() as state:
            return self._issue_session(state, account_id, now or _now())

    def open_external_session(
        self,
        account_id: str,
        issuer: str,
        subject: str,
        *,
        now: Optional[datetime] = None,
    ) -> str:
        """为已核验外部 OIDC 身份的成员签发浏览器会话；若外部身份随后解绑，该会话自动失效。"""
        clean_issuer, clean_subject = self._clean_external_identity(issuer, subject)
        moment = now or _now()
        with self._change() as state:
            account = state["accounts"].get(str(account_id))
            if not isinstance(account, dict) or self._past_due(account, moment):
                raise LookupError("没有这个账号")
            ext = account.get("external_identity")
            if (
                not isinstance(ext, dict)
                or ext.get("issuer") != clean_issuer
                or ext.get("subject") != clean_subject
            ):
                raise LookupError("外部身份未绑定到该账号")
            return self._issue_session(state, str(account_id), moment, external_auth=ext)

    def redeem_external_handoff(self, browser_session_hash: str) -> Optional[str]:
        """Mint an independent desktop session only while the confirmed SSO session is current."""
        moment = _now()
        with self._change() as state:
            item = self._valid_session(state, browser_session_hash, moment)
            if not item or not isinstance(item.get("external_auth"), dict):
                return None
            if state["accounts"][item["account"]].get("deletion"):
                return None
            return self._issue_session(state, item["account"], moment, external_auth=item["external_auth"])

    @staticmethod
    def _password_generation(account: Dict[str, Any]) -> str:
        # Each changed password has a new salt, even if the person later goes back to an older password.
        sealed = _local_password(account)
        if not sealed:
            raise LookupError("没有这个账号")
        return _digest(sealed["hash"])

    def mint_one_time(self, token: str, account_id: str) -> Tuple[str, int]:
        from src.workflow.members.one_time import PENDING

        with self.guard_session(token, account_id) as generation:
            return PENDING.mint("account:" + account_id, generation=generation)

    def redeem_one_time(self, token: str) -> Tuple[Optional[str], Optional[str], Dict[str, Any]]:
        """Consume the code and open its member session under the same local credential lock."""
        from src.workflow.members.one_time import OWNER, PENDING

        with _LOCK:
            found = PENDING.redeem_with_generation(token)
            if found is None:
                return None, None, {}
            who, generation = found
            if who == OWNER:
                return who, None, {}
            if not who.startswith("account:"):
                return None, None, {}
            account_id = who.removeprefix("account:")
            with self._change() as state:
                account = state["accounts"].get(account_id)
                if account is None or not secrets.compare_digest(generation, self._password_generation(account)):
                    raise LookupError("登录链接已失效")
                session = self._issue_session(state, account_id, _now())
                return who, session, self._public_account(account_id, account)

    @staticmethod
    def _drop_expired(state: Dict[str, Any], moment: datetime) -> None:
        stamp = _iso(moment)
        for key in [key for key, item in state["sessions"].items() if str(item.get("expires") or "") <= stamp]:
            del state["sessions"][key]

    def session(self, token: str, *, now: Optional[datetime] = None) -> Optional[Dict[str, Any]]:
        """会话令牌对应的账号（公开部分）。令牌不对、过期、账号已删都返回 None。只读，不续期。"""
        if not token or len(str(token)) > 256:
            return None
        try:
            with _LOCK:
                state = self._load()
        except (Damaged, OSError):
            return None                                # 读不出来：当作没登录，不放行
        item = self._valid_session(state, _digest(token), now or _now())
        if item is None:
            return None
        account_id = str(item["account"])
        return self._public_account(account_id, state["accounts"][account_id])

    @staticmethod
    def _past_due(account: Dict[str, Any], moment: datetime) -> bool:
        deletion = account.get("deletion")
        return isinstance(deletion, dict) and str(deletion.get("due") or "") <= _iso(moment)

    @classmethod
    def _valid_session(cls, state: Dict[str, Any], key: str, moment: datetime) -> Optional[Dict[str, Any]]:
        item = state["sessions"].get(key)
        if item is None or str(item.get("expires") or "") <= _iso(moment):
            return None
        account = state["accounts"].get(item.get("account"))
        if not isinstance(account, dict) or cls._past_due(account, moment):
            return None
        ext_auth = item.get("external_auth")
        if isinstance(ext_auth, dict):
            ext = account.get("external_identity")
            if not isinstance(ext, dict) or ext != ext_auth:
                return None
            return item
        if not _local_password(account):
            return None
        return item

    @contextmanager
    def guard_session(self, token: str, account_id: str) -> Iterator[str]:
        """Serialize issuing a new credential with revocation of this browser session."""
        with self._lock_state():
            state = self._load()
            current = self._valid_session(state, _digest(token), _now())
            if current is None or current["account"] != account_id:
                raise ReauthenticationRequired("请重新登录")
            yield self._password_generation(state["accounts"][account_id])

    def sign_out(self, token: str) -> None:
        with self._change() as state:
            state["sessions"].pop(_digest(token), None)

    # ── 注销自己的账号 ────────────────────────────────────────────────────────

    def request_deletion(self, account_id: str, token: str, *, password: Optional[str] = None,
                         now: Optional[datetime] = None) -> str:
        """凭这次的会话（和密码，没有发信时）注销：DELETION_DAYS 天后移出，所有会话现在就结束。
        已经在注销中的保持原来的日期。返回到期时刻。"""
        with self._change() as state:
            moment = now or _now()
            session = self._valid_session(state, _digest(token), moment)
            if session is None or session["account"] != account_id:
                raise ReauthenticationRequired("请重新登录")
            account = state["accounts"][account_id]
            if password is not None and not _matches(account["password"], password if isinstance(password, str)
                                                     and len(password) <= PASSWORD_MAX else ""):
                raise WrongCredentials("密码不对")
            deletion = account.get("deletion")
            if not isinstance(deletion, dict):
                deletion = {"requested": _iso(moment), "due": _iso(moment + timedelta(days=DELETION_DAYS))}
                account["deletion"] = deletion
            self._revoke_delegated_credentials(account_id, account)
            account.pop("reset", None)
            self._end_sessions(state, account_id)
            return str(deletion["due"])

    def restore(self, account_id: str, token: str, *, now: Optional[datetime] = None) -> None:
        """到期之前撤回注销。到期了（会话也就不算数了）回不来。"""
        with self._change() as state:
            moment = now or _now()
            account = state["accounts"].get(account_id)
            if account is not None and self._past_due(account, moment):
                raise NotRestorable("注销已经到期，账号回不来了")
            session = self._valid_session(state, _digest(token), moment)
            if session is None or session["account"] != account_id:
                raise ReauthenticationRequired("请重新登录")
            account.pop("deletion", None)

    def due_deletions(self, *, now: Optional[datetime] = None) -> List[Tuple[str, str]]:
        """注销已到期的账号：[(账号 id, 成员 id)]，成员 id 可能为空（还没加入就注销了）。"""
        moment = now or _now()
        with _LOCK:
            accounts = self._load()["accounts"]
        return [(key, str(item.get("member") or "")) for key, item in accounts.items() if self._past_due(item, moment)]

    def drop_account(self, account_id: str) -> None:
        with self._change() as state:
            if str(account_id) in state["accounts"]:
                self._end_sessions(state, str(account_id))
                del state["accounts"][str(account_id)]

    # ── 改登录邮箱（2026-11-24）───────────────────────────────────────────────

    def recently_signed_in(self, account_id: str, token: str, *, now: Optional[datetime] = None,
                           within: timedelta = PASSWORD_REAUTH) -> bool:
        """这次的会话是 ``within``（默认 10 分钟）内凭密码登录的。"""
        with _LOCK:
            state = self._load()
        moment = now or _now()
        session = self._valid_session(state, _digest(token), moment)
        return (session is not None and session["account"] == account_id and session.get("password_verified") is True
                and _iso(moment - within) < str(session.get("created") or "") <= _iso(moment))

    def _held(self, state: Dict[str, Any], account_id: str, address: str) -> bool:
        return any(key != account_id and item.get("email") == address for key, item in state["accounts"].items())

    def change_email(self, account_id: str, address: str) -> str:
        """马上换登录名（没有发信的服务器）。返回旧的。"""
        with self._change() as state:
            account = state["accounts"].get(account_id)
            if account is None:
                raise LookupError("没有这个账号")
            if self._held(state, account_id, address):
                raise EmailHeld("这个邮箱已经是别的账号了")
            old = account["email"]
            account["email"] = address
            account.pop("email_change", None)
            return old

    def email_link(self, account_id: str, address: str, *, now: Optional[datetime] = None) -> str:
        """发到新邮箱的确认链接：打开了才换。又要了一次就作废上一次的。"""
        with self._change() as state:
            account = state["accounts"].get(account_id)
            if account is None:
                raise LookupError("没有这个账号")
            if self._held(state, account_id, address):
                raise EmailHeld("这个邮箱已经是别的账号了")
            token = secrets.token_urlsafe(32)
            account["email_change"] = {"digest": _digest(token), "email": address,
                                       "expires": _iso((now or _now()) + EMAIL_LINK)}
            return token

    def confirm_email(self, token: str, *, now: Optional[datetime] = None) -> Tuple[str, str, str, str, str]:
        """打开了确认链接：换登录名，旧邮箱拿到一个「不是我改的」。返回（账号, 成员, 旧, 新, 撤回令牌）。"""
        moment, key = now or _now(), _digest(str(token or ""))
        with self._change() as state:
            for account_id, account in state["accounts"].items():
                pending = account.get("email_change")
                if not isinstance(pending, dict) or not secrets.compare_digest(pending["digest"], key):
                    continue
                account.pop("email_change", None)
                if pending["expires"] <= _iso(moment):
                    raise LinkGone("确认链接过期了，请重新改一次")
                if self._held(state, account_id, pending["email"]):
                    raise EmailHeld("这个邮箱已经是别的账号了")
                old, undo = account["email"], secrets.token_urlsafe(32)
                account["email"] = pending["email"]
                account["email_undo"] = {"digest": _digest(undo), "email": old, "expires": _iso(moment + EMAIL_UNDO)}
                return account_id, str(account.get("member") or ""), old, pending["email"], undo
        raise LinkGone("确认链接无效或已经用过了")

    def undo_email(self, token: str, *, now: Optional[datetime] = None) -> Tuple[str, str, str]:
        """「不是我改的」：换回旧邮箱，所有登录都结束、委托出去的凭据作废。返回（账号, 成员, 换回的邮箱）。"""
        moment, key = now or _now(), _digest(str(token or ""))
        with self._change() as state:
            for account_id, account in state["accounts"].items():
                undo = account.get("email_undo")
                if not isinstance(undo, dict) or not secrets.compare_digest(undo["digest"], key):
                    continue
                if undo["expires"] <= _iso(moment):
                    account.pop("email_undo", None)
                    raise LinkGone("撤回的期限过了")
                if self._held(state, account_id, undo["email"]):
                    raise EmailHeld("原来的邮箱已经被别的账号用了")
                account["email"] = undo["email"]
                account.pop("email_undo", None)
                account.pop("email_change", None)
                account.pop("reset", None)
                self._revoke_delegated_credentials(account_id, account)
                self._end_sessions(state, account_id)
                return account_id, str(account.get("member") or ""), undo["email"]
        raise LinkGone("没有要撤回的邮箱改动")

    # ── 更换和重置密码 ────────────────────────────────────────────────────────

    def _revoke_delegated_credentials(self, account_id: str, account: Dict[str, Any]) -> None:
        from src.workflow.ai_apps.store import AiApps
        from src.workflow.members.one_time import PENDING

        if account.get("member"):
            AiApps(self.root).disconnect_person(account["member"])
        PENDING.forget("account:" + account_id)

    def change_password(self, account_id: str, token: str, password: str, *, now: Optional[datetime] = None) -> None:
        """Replace a member password with fresh proof from the exact session to keep."""
        secret, key = _password(password), _digest(token)
        with self._change() as state:
            moment = now or _now()
            session = self._valid_session(state, key, moment)
            if session is None or session["account"] != account_id:
                raise ReauthenticationRequired("请用当前密码重新登录")
            signed_in = str(session.get("created") or "")
            if (session.get("password_verified") is not True
                    or not _iso(moment - PASSWORD_REAUTH) < signed_in <= _iso(moment)):
                raise ReauthenticationRequired("请用当前密码重新登录")
            account = state["accounts"][account_id]
            if session.get("password_replaced"):
                if _matches(account["password"], secret):
                    return  # Retry after a lost success response.
                raise ReauthenticationRequired("请用当前密码重新登录")
            if account["name"] == secret:
                raise ValueError("密码不能和名字一样")
            if _matches(account["password"], secret):
                raise ValueError("请使用不同的新密码")
            sealed = _sealed(secret)
            self._revoke_delegated_credentials(account_id, account)
            account["password"] = sealed
            account.pop("reset", None)
            self._end_sessions(state, account_id, keep=key)
            session["password_replaced"] = True
        _FAILURES.pop(str(account["email"]), None)

    def reset_link(self, account_id: str, *, now: Optional[datetime] = None) -> Tuple[str, str]:
        """给一个账号开重置令牌，返回（令牌，过期时刻）。谁有权开由入口查；新开的顶掉旧的。"""
        moment = now or _now()
        with self._change() as state:
            account = state["accounts"].get(str(account_id))
            if not _local_password(account):
                raise LookupError("没有这个账号")
            token, expires = secrets.token_urlsafe(32), _iso(moment + timedelta(hours=RESET_HOURS))
            account["reset"] = {"digest": _digest(token), "expires": expires}
            return token, expires

    def reset_password(self, token: str, password: str, *, now: Optional[datetime] = None) -> str:
        """凭重置令牌改密码，返回账号 id。令牌用一次作废；这个账号在各处的登录全部退出。"""
        secret, digest, stamp = _password(password), _digest(token), _iso(now or _now())
        with self._change() as state:
            for account_id, account in state["accounts"].items():
                if not _local_password(account):
                    continue
                reset = account.get("reset") or {}
                if reset.get("digest") and secrets.compare_digest(str(reset["digest"]), digest) \
                        and str(reset.get("expires") or "") > stamp:
                    if account.get("name") == secret:
                        raise ValueError("密码不能和名字一样")
                    sealed = _sealed(secret)
                    self._revoke_delegated_credentials(account_id, account)
                    account["password"] = sealed
                    account.pop("reset", None)
                    self._end_sessions(state, account_id)
                    _FAILURES.pop(str(account.get("email")), None)
                    return account_id
            raise LookupError("重置链接不对或已过期")
