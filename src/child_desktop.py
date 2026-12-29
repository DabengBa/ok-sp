"""Local Windows child desktop, standalone or attached to the main assistant."""
import time
from pathlib import Path

from PySide6.QtCore import QLockFile, Qt, QTimer
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QFormLayout, QGridLayout,
                               QGroupBox, QHBoxLayout, QLabel, QLineEdit, QMessageBox,
                               QPushButton, QVBoxLayout)
from shiboken6 import isValid as _qt_is_valid

import child_creds
import child_startup
import i18n

SIZES=((1920,1080),(1280,720))


def configure_control(rdp,mstsc,width,height,*,credentials=None):
    """Configure only a child connection. Never fall back to normal RDP."""
    if (width,height) not in SIZES:raise ValueError('不支持的子会话分辨率')
    rdp.Server='localhost'
    rdp.DesktopWidth=width
    rdp.DesktopHeight=height
    options=rdp.AdvancedSettings9
    options.SmartSizing=True
    options.EnableCredSspSupport=True
    options.RedirectDrives=False
    options.RedirectPrinters=False
    options.RedirectClipboard=False
    if credentials:
        domain,user,password=credentials
        if user and password is not None:
            if domain:rdp.Domain=domain
            rdp.UserName=user
            options.ClearTextPassword=password
    rdp.SecuredSettings3.KeyboardHookMode=1
    extended=rdp.QueryInterface(mstsc.IMsRdpExtendedSettings)
    extended.Property['ConnectToChildSession']=True
    if not extended.Property['ConnectToChildSession']:
        raise RuntimeError('未能确认本机子会话模式，已取消连接。')


def prepare_viewer():
    # The pinned ok-script view hosts the native ATL control. Use its window
    # management only, keeping credentials strictly in Windows Credential Manager.
    try:
        import comtypes.client
    except ModuleNotFoundError as exc:
        if exc.name not in ('comtypes','comtypes.client'):raise
        raise RuntimeError('当前助手的 Python 环境缺少 comtypes。请更新或重新安装完整包。'
                           '源码运行时，请在启动助手的环境中安装 requirements.txt。') from exc
    from ok.ui.qt.child_session import rdp_view

    class LocalView(rdp_view.RdpView):
        def start(self,size,credentials=None):
            self._create_control()
            configure_control(self._rdp,rdp_view._mstsc(),*size,credentials=credentials)
            self._session_active=True
            self._sync_native_window()
            try:self._rdp.Connect()
            except Exception:
                self._session_active=False
                self._sync_native_window()
                raise
    return LocalView


def windows():
    from ok.child_session import win_api
    return win_api


def can_switch(panel):
    updates=panel.updates
    return not (getattr(getattr(panel,'child_control',None),'active',False)
                or panel.suite.running or panel.suite.busy() or panel.worker.probe
                or getattr(panel,'pending_command',False) or getattr(panel,'managed_task',False)
                or updates.installing or updates.job or updates.stage or updates.check_job or panel.next_session)


def _prepare(panel,api):
    if api.in_child_session()[0]:
        raise RuntimeError('已在本机子会话内，请直接在这里启动游戏。')
    view=prepare_viewer()
    if not api.is_enabled():
        if not api.is_elevated():
            raise RuntimeError('首次启用 Windows 子会话需要管理员权限。请用管理员身份打开 OK-SP 后再试。')
        if QMessageBox.question(panel,i18n.t('启用 Windows 子会话？'),
                i18n.t('此操作会为本机启用 Windows 子会话，关闭助手后仍然有效。不会修改远程桌面证书。'
                       '如需自动登录，请在独立桌面窗口中手动保存凭证至 Windows 凭据管理器。是否启用？'),
                QMessageBox.Yes|QMessageBox.No,QMessageBox.No)!=QMessageBox.Yes:return None
        if not api.enable(True) or not api.is_enabled():
            raise RuntimeError('Windows 未启用子会话，请检查系统版本、权限和组策略。')
    return view


def request_desktop(panel):
    """Preview the hosted desktop, or use the original standalone handoff."""
    if getattr(panel,'child_mode',False):
        try:_host(panel).preview()
        except Exception as exc:QMessageBox.warning(panel,i18n.t('独立桌面不可用'),i18n.translate_event(str(exc)))
        return
    if not can_switch(panel):
        QMessageBox.information(panel,i18n.t('暂时无法切换'),i18n.t('请先停止任务并等候当前操作结束。'))
        return
    try:
        if not _prepare(panel,windows()):return
    except Exception as exc:
        QMessageBox.warning(panel,i18n.t('独立桌面不可用'),
                            i18n.t('请检查 Windows 远程桌面组件和 OK-SP 运行依赖。')+'\n'+i18n.translate_event(str(exc)))
        return
    if QMessageBox.question(panel,i18n.t('切换到独立桌面（测试）？'),
            i18n.t('将关闭当前助手，打开本机独立桌面。请在里面重新打开 OK-SP 和游戏。\n'
                   '已打开的游戏不会转移，也不会被关闭。请先自行退出主桌面的游戏。\n'
                   '切换后请在独立桌面内使用 F8 停止任务。'),
            QMessageBox.Yes|QMessageBox.No,QMessageBox.No)!=QMessageBox.Yes:return
    if not can_switch(panel):
        QMessageBox.information(panel,i18n.t('暂时无法切换'),i18n.t('任务状态已变化，请停止任务后再试。'))
        return
    panel.open_child_desktop=True
    if not panel.close():panel.open_child_desktop=False


class CredentialDialog(QDialog):
    """Local dialog storing child-session login in Windows Credential Manager."""
    def __init__(self,parent=None):
        super().__init__(parent)
        self.setWindowTitle('子会话自动登录凭证')
        self.setModal(True)
        root=QVBoxLayout(self)
        tip=QLabel('凭证仅加密存入本机 Windows 凭据管理器（OK-SP/ChildSession），'
                   '不会写入配置文件或日志。')
        tip.setWordWrap(True)
        root.addWidget(tip)
        form=QFormLayout()
        saved=child_creds.load()
        default_user=f'{saved[0]}\\{saved[1]}' if (saved and saved[0]) else (
            saved[1] if saved else child_creds.default_account())
        self.account=QLineEdit(default_user)
        self.password=QLineEdit()
        self.password.setEchoMode(QLineEdit.Password)
        self.password.setPlaceholderText('输入 Windows 登录密码（留空不保存）')
        form.addRow('Windows 账号',self.account)
        form.addRow('登录密码',self.password)
        root.addLayout(form)
        buttons=QHBoxLayout()
        self.clear_button=QPushButton('清除已保存凭证')
        self.clear_button.clicked.connect(self._clear)
        self.save_button=QPushButton('保存到凭据管理器')
        self.save_button.clicked.connect(self._save)
        self.cancel_button=QPushButton('取消')
        self.cancel_button.clicked.connect(self.reject)
        buttons.addWidget(self.clear_button)
        buttons.addStretch(1)
        buttons.addWidget(self.cancel_button)
        buttons.addWidget(self.save_button)
        root.addLayout(buttons)

    def _save(self):
        account=self.account.text().strip()
        pwd=self.password.text()
        if not account or not pwd:
            QMessageBox.warning(self,'请填写完整','请输入 Windows 账号和密码。')
            return
        try:
            child_creds.save(account,pwd)
        except Exception as exc:
            QMessageBox.warning(self,'保存失败',f'无法写入 Windows 凭据管理器：{exc}')
            return
        self.accept()

    def _clear(self):
        try:
            child_creds.clear()
        except Exception as exc:
            QMessageBox.warning(self,'清除失败',f'无法清除已保存凭证：{exc}')
            return
        self.accept()


class Desktop(QDialog):
    """Viewer only. Game detection and all input run inside the child Windows session."""
    def __init__(self,view,settings=None,host=None):
        super().__init__()
        self.host=host
        self.authenticated=False
        self._state_spec=('尚未连接',{})
        self._cleanup_spec=('',{})
        i18n.bind_attr(self,'setWindowTitle','OK-SP · 独立桌面（测试）')
        self.setWindowFlags(Qt.Window|Qt.WindowMinMaxButtonsHint|Qt.WindowCloseButtonHint)
        self.resize(1060,690)
        root=QVBoxLayout(self)
        bar=QHBoxLayout()
        root.addLayout(bar)
        self.state=QLabel()
        bar.addWidget(self.state,1)
        self.resolution=QComboBox()
        self.resolution.addItems([f'{w} × {h}' for w,h in SIZES])
        bar.addWidget(self.resolution)
        self.observe=QCheckBox()
        i18n.bind_attr(self.observe,'setText','仅观看')
        bar.addWidget(self.observe)
        self.connect_button=QPushButton()
        i18n.bind_attr(self.connect_button,'setText','连接本机子会话')
        self.connect_button.clicked.connect(self.start)
        bar.addWidget(self.connect_button)
        cred_row=QHBoxLayout()
        root.addLayout(cred_row)
        self.auto_login=QCheckBox('使用已保存的凭证自动登录')
        self.auto_login.setChecked(child_creds.load() is not None)
        cred_row.addWidget(self.auto_login)
        self.cred_status=QLabel(child_creds.describe())
        cred_row.addWidget(self.cred_status,1)
        self.cred_button=QPushButton('设置凭证')
        self.cred_button.clicked.connect(self.configure_credentials)
        cred_row.addWidget(self.cred_button)
        self.intro=QLabel()
        if host:
            i18n.bind_attr(self.intro,'setText','在主助手开始任务时会自动连接，也可在此提前选择分辨率并登录。')
            i18n.bind_attr(self.observe,'setToolTip','取消勾选可在预览中操作游戏或确认 Windows 提示。主助手按 F8 停止任务。')
        else:
            i18n.bind_attr(self.intro,'setText','使用独立桌面\n\n选择分辨率后，点击右上角「连接本机子会话」。\n'
                                                 '按照 Windows 提示登录，然后在此桌面重新打开 OK-SP 和游戏。\n'
                                                 '开始任务后可勾选「仅观看」，避免无意操作游戏。')
            i18n.bind_attr(self.observe,'setToolTip','阻止本窗口向独立桌面传入键鼠。手动操作或按 F8 前请取消勾选。')
        self.intro.setAlignment(Qt.AlignCenter)
        self.intro.setWordWrap(True)
        root.addWidget(self.intro,1)
        self.settings=settings
        saved=child_startup.load_selection(settings) if settings else []
        self.choices={}
        self.options=QGroupBox()
        if host:
            i18n.bind_attr(self.options,'setTitle','仅在手动连接并确认后清理自启程序（自动连接时跳过）')
        else:
            i18n.bind_attr(self.options,'setTitle','新建独立桌面时关闭这些自启程序（可选）')
        grid=QGridLayout(self.options)
        for i,name in enumerate(child_startup.APPS):
            box=QCheckBox()
            i18n.bind_attr(box,'setText',name)
            box.setChecked(name in saved)
            grid.addWidget(box,i//3,i%3)
            self.choices[name]=box
        warning=QLabel()
        i18n.bind_attr(warning,'setText','登录后 3 分钟内会强制结束勾选的程序，包括期间手动打开的同名程序。'
                                        '程序可能短暂出现，未保存的内容可能丢失。重连时跳过，主桌面启动项保持不变。')
        warning.setWordWrap(True)
        grid.addWidget(warning,grid.rowCount(),0,1,3)
        root.addWidget(self.options)
        self.cleanup=None
        self.cleanup_timer=QTimer(self)
        self.cleanup_timer.setInterval(2000)
        self.cleanup_timer.timeout.connect(self.scan_startup)
        self.cleanup_status=QLabel()
        bar.addWidget(self.cleanup_status)
        self.cancel_cleanup=QPushButton()
        i18n.bind_attr(self.cancel_cleanup,'setText','停止清理')
        self.cancel_cleanup.hide()
        self.cancel_cleanup.clicked.connect(self.stop_cleanup)
        bar.addWidget(self.cancel_cleanup)
        self.view=view(self)
        self.view.hide()
        root.addWidget(self.view,1)
        hint=QLabel()
        if host:
            i18n.bind_attr(hint,'setText','请在主助手控制任务，按 F8 停止。需要手动操作游戏时取消「仅观看」。'
                                          '可最小化此预览，请勿最小化游戏；结束时直接点击右上角 × 会停止任务并注销此桌面。')
        else:
            i18n.bind_attr(hint,'setText','在此桌面打开 OK-SP 和游戏，保持游戏窗口可见。切回主桌面即可使用自己的鼠标。'
                                          '结束时直接点击右上角 ×，即可退出并注销此桌面。')
        hint.setWordWrap(True)
        root.addWidget(hint)
        self.view.connected.connect(self.connected)
        self.view.login_complete.connect(self.logged_in)
        self.view.logon_error.connect(lambda code:self._set_state('请检查 Windows 登录状态或更新已保存凭证（{code}）',code=code))
        self.view.disconnected.connect(self.disconnected)
        self.observe.toggled.connect(self.view.set_view_only)
        self.active=False
        self._set_state('尚未连接')
        i18n.on_change(self._retranslate)

    def _set_state(self,text,**kwargs):
        self._state_spec=(text,kwargs)
        if _qt_is_valid(self.state):
            self.state.setText(i18n.t(text,**kwargs) if text else '')

    def _set_cleanup_status(self,text,**kwargs):
        self._cleanup_spec=(text,kwargs)
        if _qt_is_valid(self.cleanup_status):
            self.cleanup_status.setText(i18n.t(text,**kwargs) if text else '')

    def _retranslate(self):
        if not _qt_is_valid(self):return
        self._set_state(self._state_spec[0],**self._state_spec[1])
        self._set_cleanup_status(self._cleanup_spec[0],**self._cleanup_spec[1])

    def configure_credentials(self):
        dlg=CredentialDialog(self)
        if dlg.exec():
            has_cred=child_creds.load() is not None
            self.auto_login.setChecked(has_cred)
            self.cred_status.setText(child_creds.describe())

    def set_active(self,active):
        self.active=active
        self.connect_button.setEnabled(not active)
        self.resolution.setEnabled(not active)
        self.auto_login.setEnabled(not active)
        self.cred_button.setEnabled(not active)
        self.options.setVisible(not active)
        self.intro.setVisible(not active)
        self.view.setVisible(active)

    def connected(self):
        self.set_active(True)
        self._set_state('已连接 · 等待 Windows 登录')

    def logged_in(self):
        if not self.active:return
        self.authenticated=True
        if self.host:
            self.observe.setChecked(True)
            self._set_state('已登录 · 请在主助手控制任务')
        else:self._set_state('已登录 · 请在此桌面打开 OK-SP 和游戏')
        if self.active and self.cleanup and self.cleanup.begin():
            self.cancel_cleanup.show()
            self.cleanup_timer.start()
            self.scan_startup()

    def scan_startup(self):
        if not self.cleanup:return
        try:
            running=self.cleanup.scan()
        except Exception:
            self.stop_cleanup()
            self._set_cleanup_status('无法核对会话，已停止清理')
            return
        self._set_cleanup_status('已结束 {stopped} 个进程 · 失败 {failed}',
                                 stopped=self.cleanup.stopped,failed=len(self.cleanup.failed))
        if not running:self.stop_cleanup()

    def stop_cleanup(self):
        self.cleanup_timer.stop()
        self.cancel_cleanup.hide()
        self.cleanup=None

    def start(self,*,automatic=False):
        if self.active:return
        self._set_cleanup_status('')
        try:
            api=windows()
            if not api.is_enabled() or api.in_child_session()[0]:
                raise RuntimeError('请在主桌面启用 Windows 子会话后再试。')
            names=[name for name,box in self.choices.items() if box.isChecked()]
            if names and not automatic and api.child_session_id() is None:
                display_names=', '.join(i18n.t(n) for n in names) if i18n.get_language()=='en_US' else '、'.join(names)
                if QMessageBox.question(self,i18n.t('确认清理新建子会话的自启程序？'),
                        i18n.t('登录后 3 分钟内将强制结束以下程序，未保存的内容可能丢失。')+'\n'+display_names,
                        QMessageBox.Yes|QMessageBox.No,QMessageBox.No)!=QMessageBox.Yes:return
                if api.child_session_id() is None:self.cleanup=child_startup.Cleanup(api,names)
            if names and not self.cleanup:self._set_cleanup_status('已跳过自启清理')
            if not automatic and self.settings and names!=child_startup.load_selection(self.settings):
                try:child_startup.save_selection(self.settings,names)
                except OSError:QMessageBox.warning(self,i18n.t('保存失败'),i18n.t('自启程序选择仅对本次连接生效。'))
            if self.host:self.observe.setChecked(False)
            self.set_active(True)
            self._set_state('正在连接本机子会话…')
            creds=child_creds.load() if self.auto_login.isChecked() else None
            size=SIZES[self.resolution.currentIndex()]
            if creds:self.view.start(size,credentials=creds)
            else:self.view.start(size)
        except Exception as exc:
            if automatic:
                self.set_active(False)
                self._set_state('连接失败')
                raise
            self.disconnected(None)
            QMessageBox.warning(self,i18n.t('连接失败'),i18n.translate_event(str(exc)))

    def disconnected(self,code):
        self.authenticated=False
        self.stop_cleanup()
        self.set_active(False)
        if code is None:
            self._set_state('连接失败')
            raw='连接失败'
        else:
            self._set_state('已断开（{code}）· 可重新连接',code=code)
            raw=f'已断开（{code}）· 可重新连接'
        if self.host:self.host.lost(raw)

    def closeEvent(self,event):
        prompt=i18n.t('关闭此窗口将停止任务并注销子会话，里面的游戏和全部程序都会关闭。确定退出吗？' if self.host else
                      '关闭此窗口将退出并注销子会话，里面的游戏和全部程序都会关闭。确定退出吗？')
        if self.active and QMessageBox.question(self,i18n.t('退出并注销子会话？'),prompt,
                QMessageBox.Yes|QMessageBox.No,QMessageBox.No)!=QMessageBox.Yes:
            event.ignore()
            return
        should_logoff=self.active
        self.stop_cleanup()
        if should_logoff:
            _signal_child_bus_stop()
        if self.host:
            host=self.host
            host.lost('已关闭独立桌面')
            host.release()
        if should_logoff:
            try:
                logoff_child_session()
            except Exception as exc:
                parent=self if (_qt_is_valid(self) and self.isVisible()) else None
                QMessageBox.warning(parent,i18n.t('注销子会话失败'),i18n.translate_event(str(exc)))
        event.accept()

    def reject(self):
        # Escape must not tear down the viewer without a disconnect warning.
        self.close()


class _Host:
    """Keep one non-modal viewer per panel and dispatch only after Windows login."""
    def __init__(self,panel):
        self.panel=panel
        self.dialog=None
        self.pending=None
        self.bound=None
        self.timer=QTimer()
        self.timer.timeout.connect(self.poll)

    def preview(self):
        if self.dialog is None:
            api=windows()
            if _active_child(api):
                QMessageBox.information(self.panel,i18n.t('已复用子会话'),i18n.t('请切换到已连接的独立桌面窗口查看。'))
                return
            view=_prepare(self.panel,api)
            if not view:return
            self.open(view)
        self.dialog.showNormal()
        self.dialog.raise_()
        self.dialog.activateWindow()

    def open(self,view):
        settings=Path(self.panel.cfgpath).with_name('settings-child-desktop.json')
        self.dialog=Desktop(view,settings,self)
        self.dialog.show()

    def connect(self,ready,failed):
        if self.pending:
            failed('正在连接独立桌面，请勿重复启动')
            return
        self.pending=(ready,failed)
        self.bound=None
        self.deadline=time.monotonic()+180
        self.timer.start(0)

    def poll(self):
        # The native control may pump a nested event loop while asking for
        # credentials. Never start a second connection from such a loop.
        self.timer.stop()
        request=self.pending
        control=self.panel.child_control
        if not request and not (self.bound and control.active):
            self.bound=None
            return
        try:
            api=windows()
            sid=_active_child(api)
            if not request:
                if sid!=self.bound:self.lost('独立桌面连接已中断')
                else:self.timer.start(500)
                return
            if time.monotonic()>=self.deadline:
                self.lost('等待 Windows 登录超时，请登录后重新开始任务。')
                return
            dialog=self.dialog
            if not sid and not dialog:
                view=_prepare(self.panel,api)
                if self.pending is not request:return
                if not view:
                    self.lost('已取消启用 Windows 子会话')
                    return
                self.open(view)
                dialog=self.dialog
            if dialog and not dialog.active:
                dialog.showNormal()
                dialog.start(automatic=True)
                sid=None
            if self.pending is not request:return
            if not sid or (dialog and not dialog.authenticated):
                self.timer.start(250)
                return
        except Exception as exc:
            if self.pending is request:self.lost('独立桌面连接失败 · '+str(exc))
            return
        self.pending=None
        self.bound=sid
        self.timer.start(500)
        request[0](sid)

    def lost(self,message):
        pending,bound=self.pending,self.bound
        self.cancel()
        if pending:pending[1](message)
        elif bound and self.panel.child_control.active:self.panel.child_control.stop()

    def cancel(self):
        self.pending=self.bound=None
        self.timer.stop()

    def release(self):
        dialog,self.dialog=self.dialog,None
        if dialog:
            dialog.host=None
            dialog.stop_cleanup()
            dialog.hide()
            dialog.view.dispose()
            dialog.deleteLater()


def _signal_child_bus_stop():
    try:
        from project_paths import ROOT
        bus=ROOT/'runtime'/'agent_bus_child'
        if bus.is_dir():
            (bus/'stop_combat_assist.request').write_text('stop',encoding='utf-8')
            (bus/'stop.request').write_text('stop',encoding='utf-8')
    except OSError:
        pass


def logoff_child_session(api=None):
    """Sign out the local Windows child session safely. Never logs off the current session."""
    if api is None:
        api=windows()
    if api.in_child_session()[0]:
        return False
    sid=api.child_session_id()
    current=api.current_session_id()
    if isinstance(sid,bool) or not isinstance(sid,int) or sid<=0 or sid==current:
        return False
    import win32ts
    win32ts.WTSLogoffSession(win32ts.WTS_CURRENT_SERVER_HANDLE,sid,False)
    return True


def _active_child(api):
    if api.in_child_session()[0]:
        raise RuntimeError('已在子会话内，不能再次连接子会话。')
    sid=api.child_session_id()
    if sid and sid!=api.current_session_id() and api.session_state(sid)=='Active':
        return sid
    return None


def _host(panel):
    if getattr(panel,'_desktop_host',None) is None:panel._desktop_host=_Host(panel)
    return panel._desktop_host


def ensure_connected(panel,ready,failed):
    """Call ready(session_id) on the GUI thread once, or failed(reason)."""
    _host(panel).connect(ready,failed)


def cancel_connect(panel):
    """Cancel pending dispatch. A late login can never start the old task."""
    host=getattr(panel,'_desktop_host',None)
    if host:host.cancel()


def dispose_desktop(panel):
    host=getattr(panel,'_desktop_host',None)
    if host:
        host.cancel()
        host.release()
        panel._desktop_host=None


def view_lock(runtime):
    import os,win32ts
    sid=win32ts.ProcessIdToSessionId(os.getpid())
    return QLockFile(str(Path(runtime)/f'child-view-{sid}.lock'))


def viewer_running(runtime):
    lock=view_lock(runtime)
    if lock.tryLock(0):
        lock.unlock()
        return False
    return lock.error()==QLockFile.LockError.LockFailedError


def offer_reconnect(runtime,app_lock):
    """Allow access to a disconnected guest without starting a second worker."""
    try:
        api=windows()
        child=api.child_session_id()
        if child is None or api.in_child_session()[0]:return False
        pid,_,_=app_lock.getLockInfo()
        if not pid or api.process_session_id(pid)!=child:return False
    except (OSError,ImportError,TypeError,ValueError):
        return False
    if QMessageBox.question(None,i18n.t('重新连接独立桌面？'),
            i18n.t('OK-SP 正在 Windows 子会话中运行。要打开独立桌面窗口吗？'),
            QMessageBox.Yes|QMessageBox.No,QMessageBox.No)==QMessageBox.Yes:
        show_desktop(runtime)
    return True


def show_desktop(runtime,app_lock=None):
    lock=view_lock(runtime)
    if not lock.tryLock(0):
        QMessageBox.information(None,i18n.t('独立桌面'),i18n.t('请切换到已经打开的独立桌面窗口。'))
        return
    try:
        if app_lock is not None:app_lock.unlock()
        dialog=Desktop(prepare_viewer(),Path(runtime).parent/'settings-child-desktop.json')
        try:dialog.exec()
        finally:dialog.view.dispose()
    except Exception as exc:
        QMessageBox.warning(None,i18n.t('独立桌面不可用'),i18n.translate_event(str(exc)))
    finally:lock.unlock()
