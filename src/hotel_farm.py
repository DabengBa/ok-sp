"""Single-room farm loop for Hilbert Hotel (exit after first room and retry)."""
import re
from hotel_resume import names
from hotel_route import PREFIX
from vision import Seen

PAUSE_EXIT_DEADLINE = 20.
DIALOG_DEADLINE = 20.
LOAD_DEADLINE = 30.
FARM_PAUSE_LABEL = PREFIX + '单间速刷 · 打开暂停菜单'
PROGRESS_RE = re.compile(r'[1-9][0-9]?/(?:8|12)')


def pause_exit_button(v, img):
    """Return the 720p centre of 退出战斗 on a verified hotel pause menu."""
    if v is None or img is None:
        return None
    header = names(v, img, (18, 25, 337, 250))
    if '暂停中' not in header or '进度' not in header:
        return None
    progress = [s for s in header if PROGRESS_RE.fullmatch(s)]
    if not progress:
        progress = names(v, img, (29, 131, 119, 164), 3)
    if len(progress) != 1 or not PROGRESS_RE.fullmatch(progress[0]):
        return None
    current, total = map(int, progress[0].split('/'))
    if current >= total:
        return None
    for scale in (2, 2.5):
        rows = v.words(img, 22, 500, 306, 686, .84, scale)
        exits = [(x, y) for t, x, y in rows if t in ('退出战斗', '退出旅馆') and y > 642 and 90 < x < 180]
        if len(exits) != 1:
            continue
        keep = any(t == '保留进度' and 90 < x < 180 and abs(y - 597) < 12 for t, x, y in rows)
        cont = (any(t == '继续' and y < 555 for t, x, y in rows)
                or names(v, img, (81, 516, 157, 562), 1.5) == ['继续'])
        if keep and cont:
            return exits[0]
    return None


def settle_confirm_button(v, img):
    """Return the 720p centre of 确认 on the early-settlement dialog."""
    if v is None or img is None:
        return None
    for scale in (1.5, 2):
        prompt = names(v, img, (410, 355, 870, 415), scale)
        if not any('当前进度可获得以上奖励' in s or '是否结算' in s for s in prompt):
            continue
        buttons = v.words(img, 415, 480, 860, 536, .82, scale)
        cancels = [(x, y) for t, x, y in buttons if t == '取消' and x < 640]
        confirms = [(x, y) for t, x, y in buttons if t == '确认' and x > 640]
        if len(cancels) == 1 and len(confirms) == 1:
            return confirms[0]
    return None


def stay_ended_buttons(v, img):
    """Return {'exit': (x, y), 'retry': (x, y)} on the 住宿中止 screen."""
    if v is None or img is None:
        return None
    for scale in (1.5, 2):
        title = names(v, img, (520, 12, 760, 65), scale)
        if '住宿中止' not in title:
            continue
        buttons = v.words(img, 400, 630, 880, 690, .82, scale)
        exits = [(x, y) for t, x, y in buttons if t == '退出' and x < 640]
        retries = [(x, y) for t, x, y in buttons if t == '重新挑战' and x > 640]
        if len(exits) == 1 and len(retries) == 1:
            return {'exit': exits[0], 'retry': retries[0]}
    return None


class SingleRoomFarm:
    """Exit and settle after clearing room 1, retrying up to `target` runs."""

    def __init__(self):
        self.phase = ''
        self.completed = 0
        self.target = 1
        self.halted = False
        self.counted = False
        self.last = None
        self.until = 0.
        self.deadline = 0.

    def interrupt(self):
        self.last = None

    def reset_for_next_run(self):
        self.phase = ''
        self.counted = False
        self.last = None
        self.until = 0.
        self.deadline = 0.

    def stop(self, text):
        self.halted = True
        self.last = None
        return Seen(PREFIX + text)

    def _confirm(self, key, label, point):
        old = self.last
        self.last = (key, point)
        if not old or old[0] != key or max(abs(a - b) for a, b in zip(old[1], point)) > 6:
            return Seen(PREFIX + '核对' + label)
        return Seen(PREFIX + label, 'click', tuple(2 * n for n in point))

    def begin(self, target, now):
        self.target = max(1, int(target))
        if self.last is None or self.last[0] != 'esc':
            self.last = ('esc', (0, 0))
            return Seen(PREFIX + f'单间速刷 {self.completed}/{self.target} · 准备打开暂停菜单')
        return Seen(FARM_PAUSE_LABEL, 'menu')

    def record(self, now):
        if not self.last:
            return
        key, _ = self.last
        self.last = None
        if key == 'esc':
            self.phase = 'esc'
            self.counted = False
            self.until = now + .45
            self.deadline = now + PAUSE_EXIT_DEADLINE
        elif key == 'exit_fight':
            self.phase = 'exit_fight'
            self.until = now + .5
            self.deadline = now + DIALOG_DEADLINE
        elif key == 'confirm_settle':
            self.phase = 'confirm_settle'
            self.until = now + .8
            self.deadline = now + LOAD_DEADLINE
        elif key == 'retry':
            self.phase = 'retry'
            self.until = now + 1.0
            self.deadline = now + LOAD_DEADLINE
        elif key == 'exit_done':
            self.phase = 'exit_done'
            self.until = now + 1.0
            self.deadline = now + LOAD_DEADLINE

    def still_valid(self, v, img):
        """Re-check button position before dispatching a delayed background click."""
        if not self.last:
            return False
        key, previous = self.last
        if key == 'exit_fight':
            point = pause_exit_button(v, img)
        elif key == 'confirm_settle':
            point = settle_confirm_button(v, img)
        elif key in ('retry', 'exit_done'):
            buttons = stay_ended_buttons(v, img)
            point = buttons['retry' if key == 'retry' else 'exit'] if buttons else None
        else:
            return False
        return bool(point and max(abs(a - b) for a, b in zip(point, previous)) <= 6)

    def observe(self, v, img, now):
        if now >= self.deadline:
            reasons = {
                'esc': '未能核对暂停页退出战斗按钮',
                'exit_fight': '未能核对结算确认弹窗',
                'confirm_settle': '未能进入住宿中止结算页',
                'retry': '重新挑战后未确认进入下一轮',
                'exit_done': '退出后画面未切换',
            }
            return self.stop(f'单间速刷 {self.completed}/{self.target} · '
                             + reasons.get(self.phase, '状态超时') + '，已停止')
        if now < self.until:
            return Seen(PREFIX + f'单间速刷 {self.completed}/{self.target} · 等待画面更新')
        if self.phase == 'esc':
            point = pause_exit_button(v, img)
            if point:
                return self._confirm('exit_fight', '退出战斗', point)
            return Seen(PREFIX + f'单间速刷 {self.completed}/{self.target} · 等待暂停菜单')
        if self.phase == 'exit_fight':
            point = settle_confirm_button(v, img)
            if point:
                return self._confirm('confirm_settle', '确认结算', point)
            return Seen(PREFIX + f'单间速刷 {self.completed}/{self.target} · 等待结算确认弹窗')
        if self.phase == 'confirm_settle':
            buttons = stay_ended_buttons(v, img)
            if not buttons:
                return Seen(PREFIX + f'单间速刷 {self.completed}/{self.target} · 等待住宿中止页面')
            if not self.counted:
                self.completed += 1
                self.counted = True
            if self.completed >= self.target:
                return self._confirm('exit_done', f'单间速刷完成 {self.completed}/{self.target} · 退出', buttons['exit'])
            return self._confirm('retry', f'单间速刷 {self.completed}/{self.target} · 重新挑战', buttons['retry'])
        if self.phase == 'retry':
            return Seen(PREFIX + f'单间速刷 {self.completed}/{self.target} · 等待新轮选卡')
        if self.phase == 'exit_done':
            if stay_ended_buttons(v, img):
                return Seen(PREFIX + f'单间速刷完成 {self.completed}/{self.target} · 等待退出')
            return self.stop(f'单间速刷完成 {self.completed}/{self.target}，已退出')
        return Seen(PREFIX + f'单间速刷 {self.completed}/{self.target} · 等待画面更新')
