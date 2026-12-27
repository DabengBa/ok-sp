"""Per-install, opt-in GitHub update transport. Never change the process proxy."""
from contextlib import contextmanager
from contextvars import ContextVar
import json
from pathlib import Path
import re
import threading
from urllib import request
from urllib.error import HTTPError
from urllib.parse import urlsplit

from pyappify import package_update as pu
from config_store import atomic_write_text

FILE='ok-sp-update-network.json'
DEFAULT=('default','')
MODE_NAMES=(('保持原设置','default'),('跟随系统代理','system'),
            ('手动 HTTP 代理','manual'),('直连','direct'))
_lock=threading.Lock()
_session=ContextVar('oksp_github_update_opener',default=None)


def validate(mode,address=''):
    if mode not in {key for _,key in MODE_NAMES}:
        raise ValueError('无效的代理模式')
    if mode!='manual':return mode,''
    message='请填写 HTTP 代理地址和端口，不含用户名、密码或路径。'
    if not isinstance(address,str):raise ValueError(message)
    raw=address.strip()
    if len(raw)>512 or not re.fullmatch(r'http://(?:[A-Za-z0-9][A-Za-z0-9.-]*|\[[0-9a-fA-F:]+\]):[0-9]{1,5}/?',raw,re.I):
        raise ValueError(message)
    try:
        parsed=urlsplit(raw)
        host,port=parsed.hostname,parsed.port
        if not host or not port:raise ValueError
        # urlsplit already checks bracketed IPv6. Check DNS label boundaries
        # before handing other host names to the system resolver.
        if ':' not in host:
            name=host.removesuffix('.')
            if len(name)>253 or not all(re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?',label)
                                        for label in name.split('.')):raise ValueError
    except ValueError:raise ValueError(message) from None
    return mode,raw.rstrip('/')


def load():
    try:folder=pu.find_app_dir()
    except (OSError,RuntimeError,ValueError):return DEFAULT
    if not folder:return DEFAULT
    path=Path(folder)/FILE
    try:
        record=json.loads(path.read_text('utf-8'))
        if not isinstance(record,dict):raise ValueError
        return validate(record.get('mode'),record.get('address',''))
    except FileNotFoundError:return DEFAULT
    except (ValueError,OSError,TypeError):
        raise ValueError('更新代理设置无效，请在更新设置中重新保存。') from None


def save(mode,address=''):
    mode,address=validate(mode,address)
    folder=pu.find_app_dir()
    if not folder:raise RuntimeError('更新目录不可用')
    atomic_write_text(Path(folder)/FILE,json.dumps(dict(mode=mode,address=address),indent=2)+'\n')
    return mode,address


def _github(url):
    try:
        p=urlsplit(url)
        host=p.hostname or ''
        return (p.scheme=='https' and p.username is None and p.password is None and p.port in (None,443) and
                (host=='github.com' or host.endswith(('.github.com','.githubusercontent.com'))))
    except ValueError:return False


class _Redirect(request.HTTPRedirectHandler):
    def redirect_request(self,req,fp,code,msg,headers,newurl):
        if not _github(newurl):
            raise OSError('GitHub 更新链接重定向到非 GitHub 地址')
        result=super().redirect_request(req,fp,code,msg,headers,newurl)
        if result is not None and req.host!=result.host:
            for header in ('Authorization','Proxy-authorization','Cookie'):
                result.remove_header(header)
        return result


class _ManualProxy(request.ProxyHandler):
    """Keep explicit HTTPS tunnels independent of Windows and NO_PROXY bypasses."""
    def __init__(self,address):
        super().__init__({'https':validate('manual',address)[1]})

    def proxy_open(self,req,proxy,protocol):
        # Only validated, credential-free HTTP proxies are allowed in this
        # mode. urllib's HTTPS handler performs CONNECT after set_proxy.
        req.set_proxy(urlsplit(proxy).netloc,'http')


def opener(mode,address):
    if mode=='manual':
        return request.build_opener(_ManualProxy(address),_Redirect())
    if mode=='system':
        # Windows getproxies() short-circuits the registry when NO_PROXY alone
        # is set. The explicit system option must still use Internet Options.
        system=getattr(request,'getproxies_registry',request.getproxies)
        config=system() or {}
        proxy=config.get('https') or config.get('http')
        proxies={'https':proxy} if proxy else {}
    else:
        proxies={}
    return request.build_opener(request.ProxyHandler(proxies),_Redirect())


def _adapter(original):
    def scoped_open(url,timeout,headers=None):
        transport=_session.get()
        if transport is None or not _github(url):
            return original(url,timeout,headers) if headers is not None else original(url,timeout)
        req=request.Request(url,headers={'User-Agent':pu._user_agent(),**(headers or {})})
        try:
            return transport.open(req,timeout=timeout)
        except HTTPError:
            raise
        except (OSError,ValueError):
            raise OSError('GitHub 更新连接失败，请检查更新代理设置。') from None
    return scoped_open


_users=0
_active=None
_prior=None


@contextmanager
def github_requests():
    """Scope both the planner and the streamed ZIP to this update thread.

    PyAppify 1.0.29 routes GitHub release metadata, manifests and payloads
    through package_update._open. Its automatic source planner uses the same
    function. Other threads, and MirrorChyan calls, retain their own behavior.
    """
    global _users,_active,_prior
    mode,address=load()
    if mode=='default':
        yield
        return
    transport=opener(mode,address)
    with _lock:
        if not _users:
            _prior=pu._open
            _active=_adapter(_prior)
            pu._open=_active
        _users+=1
    token=_session.set(transport)
    try:
        yield
    finally:
        _session.reset(token)
        with _lock:
            _users-=1
            if not _users:
                if pu._open is _active:pu._open=_prior
                _active=_prior=None
