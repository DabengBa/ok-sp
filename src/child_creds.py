"""Local Windows Credential Manager storage for OK-SP child-session auto-login.

Stores credentials encrypted via Windows DPAPI (CRED_TYPE_GENERIC, per-user
CRED_PERSIST_LOCAL_MACHINE) under target 'OK-SP/ChildSession'. Never writes
plaintext passwords to disk, settings files, logs, or version control.
"""
from __future__ import annotations

import getpass
import sys

TARGET = 'OK-SP/ChildSession'


def default_account() -> str:
    try:
        import win32api
        return win32api.GetUserNameEx(2)
    except Exception:
        return ''


def split_account(account: str) -> tuple[str, str]:
    text = (account or '').strip()
    sep = text.find('\\')
    if 0 < sep < len(text) - 1:
        return text[:sep].strip(), text[sep + 1:].strip()
    return '', text


def load() -> tuple[str, str, str] | None:
    """Return (domain, user, password) from Windows Credential Manager, or None."""
    try:
        import win32cred
        cred = win32cred.CredRead(TARGET, win32cred.CRED_TYPE_GENERIC, 0)
    except Exception:
        return None
    user_raw = str(cred.get('UserName') or '').strip()
    blob = cred.get('CredentialBlob')
    if not user_raw or blob is None:
        return None
    if isinstance(blob, bytes):
        password = blob.decode('utf-16-le', errors='strict')
    else:
        password = str(blob)
    domain, user = split_account(user_raw)
    if not user:
        return None
    return domain, user, password


def save(account: str, password: str) -> bool:
    """Persist credentials in Windows Credential Manager (never plaintext files)."""
    domain, user = split_account(account)
    if not user or password is None:
        raise ValueError('账号不能为空')
    import win32cred
    full_user = f'{domain}\\{user}' if domain else user
    win32cred.CredWrite({
        'Type': win32cred.CRED_TYPE_GENERIC,
        'TargetName': TARGET,
        'UserName': full_user,
        'CredentialBlob': password,
        'Persist': win32cred.CRED_PERSIST_LOCAL_MACHINE,
        'Comment': 'OK-SP local child-session auto-login',
    }, 0)
    return True


def clear() -> bool:
    """Remove saved child-session credentials from Windows Credential Manager."""
    try:
        import win32cred
        win32cred.CredDelete(TARGET, win32cred.CRED_TYPE_GENERIC, 0)
        return True
    except Exception as exc:
        if getattr(exc, 'winerror', None) == 1168:  # ERROR_NOT_FOUND
            return False
        raise


def describe() -> str:
    cred = load()
    if not cred:
        return '未保存凭证'
    domain, user, _ = cred
    label = f'{domain}\\{user}' if domain else user
    return f'已保存：{label}'


def _main(argv: list[str]) -> int:
    action = (argv[1] if len(argv) > 1 else 'status').strip().lower()
    if action == 'status':
        print(describe())
        return 0
    if action == 'clear':
        removed = clear()
        print('已清除保存的凭证' if removed else '当前没有已保存的凭证')
        return 0
    if action == 'set':
        default = default_account()
        prompt = f'Windows 账号 [{default}]: ' if default else 'Windows 账号 (如 COMPUTER\\user): '
        account = input(prompt).strip() or default
        password = getpass.getpass('Windows 密码（输入不回显，仅存入 Windows 凭据管理器）: ')
        save(account, password)
        print(describe())
        return 0
    print('用法: python src/child_creds.py [status|set|clear]')
    return 2


if __name__ == '__main__':
    raise SystemExit(_main(sys.argv))
