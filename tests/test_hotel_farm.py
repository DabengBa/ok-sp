from unittest import TestCase
from unittest.mock import Mock, patch

import numpy as np

from actions import DEFAULTS
from hotel import Hotel
from hotel_farm import (
    DIALOG_DEADLINE,
    LOAD_DEADLINE,
    PAUSE_EXIT_DEADLINE,
    SingleRoomFarm,
    pause_exit_button,
    settle_confirm_button,
    stay_ended_buttons,
)


def _vision(mapping):
    reader = Mock()

    def words(_img, x1, y1, x2, y2, _score=0.7, _scale=1.0):
        for (rx1, ry1, rx2, ry2), items in mapping.items():
            if (x1, y1, x2, y2) == (rx1, ry1, rx2, ry2):
                return items
        return []

    reader.words.side_effect = words
    return reader


PAUSE_WORDS = {
    (18, 25, 337, 250): [('暂停中', 119, 62), ('进度', 56, 122), ('1/12', 61, 146)],
    (22, 500, 306, 686): [('继续', 112, 536), ('保留进度', 127, 595), ('退出战斗', 128, 654)],
}
SETTLE_WORDS = {
    (410, 355, 870, 415): [('当前进度可获得以上奖励，是否结算？', 634, 384)],
    (415, 480, 860, 536): [('取消', 524, 508), ('确认', 752, 508)],
}
ENDED_WORDS = {
    (520, 12, 760, 65): [('住宿中止', 638, 36)],
    (400, 630, 880, 690): [('退出', 529, 658), ('重新挑战', 752, 658)],
}


class SingleRoomFarmOCRTests(TestCase):
    def setUp(self):
        self.img = np.zeros((720, 1280, 3), np.uint8)

    def test_pause_exit_button_requires_exit_not_unstuck(self):
        self.assertEqual(pause_exit_button(_vision(PAUSE_WORDS), self.img), (128, 654))
        only_unstuck = dict(PAUSE_WORDS)
        only_unstuck[(22, 500, 306, 686)] = [
            ('继续', 112, 536),
            ('保留进度', 127, 595),
            ('脱离卡死', 1194, 658),
        ]
        self.assertIsNone(pause_exit_button(_vision(only_unstuck), self.img))

    def test_pause_exit_button_rejects_final_floor(self):
        final_words = dict(PAUSE_WORDS)
        final_words[(18, 25, 337, 250)] = [('暂停中', 119, 62), ('进度', 56, 122), ('12/12', 61, 146)]
        self.assertIsNone(pause_exit_button(_vision(final_words), self.img))

    def test_settle_confirm_button_requires_both_buttons(self):
        self.assertEqual(settle_confirm_button(_vision(SETTLE_WORDS), self.img), (752, 508))
        missing_cancel = dict(SETTLE_WORDS)
        missing_cancel[(415, 480, 860, 536)] = [('确认', 752, 508)]
        self.assertIsNone(settle_confirm_button(_vision(missing_cancel), self.img))

    def test_stay_ended_buttons_returns_exit_and_retry(self):
        self.assertEqual(
            stay_ended_buttons(_vision(ENDED_WORDS), self.img),
            {'exit': (529, 658), 'retry': (752, 658)},
        )


class SingleRoomFarmStateTests(TestCase):
    def setUp(self):
        self.img = np.zeros((720, 1280, 3), np.uint8)
        self.farm = SingleRoomFarm()

    def test_two_run_cycle_retries_then_exits_and_halts(self):
        # Begin requires 2 matching frames before sending Esc.
        s1 = self.farm.begin(2, 0.0)
        self.assertEqual(s1.action, '')
        s2 = self.farm.begin(2, 0.1)
        self.assertEqual(s2.action, 'menu')
        self.farm.record(0.1)
        self.assertEqual(self.farm.phase, 'esc')

        # Pause menu -> 退出战斗.
        pv = _vision(PAUSE_WORDS)
        self.assertEqual(self.farm.observe(pv, self.img, 0.6).action, '')
        click_exit = self.farm.observe(pv, self.img, 0.7)
        self.assertEqual((click_exit.action, click_exit.point), ('click', (256, 1308)))
        self.farm.record(0.7)
        self.assertEqual(self.farm.phase, 'exit_fight')

        # Confirm dialog -> 确认.
        sv = _vision(SETTLE_WORDS)
        self.assertEqual(self.farm.observe(sv, self.img, 1.3).action, '')
        click_ok = self.farm.observe(sv, self.img, 1.4)
        self.assertEqual((click_ok.action, click_ok.point), ('click', (1504, 1016)))
        self.farm.record(1.4)
        self.assertEqual(self.farm.phase, 'confirm_settle')

        # Ended screen (run 1/2) -> count once, click 重新挑战.
        ev = _vision(ENDED_WORDS)
        self.assertEqual(self.farm.observe(ev, self.img, 2.3).action, '')
        self.assertEqual(self.farm.completed, 1)
        click_retry = self.farm.observe(ev, self.img, 2.4)
        self.assertEqual(self.farm.completed, 1)
        self.assertEqual((click_retry.action, click_retry.point), ('click', (1504, 1316)))
        self.farm.record(2.4)
        self.assertEqual(self.farm.phase, 'retry')

        # Transition into run 2.
        self.farm.reset_for_next_run()
        self.assertEqual(self.farm.begin(2, 10.0).action, '')
        self.assertEqual(self.farm.begin(2, 10.1).action, 'menu')
        self.farm.record(10.1)
        self.farm.observe(pv, self.img, 10.6)
        self.farm.observe(pv, self.img, 10.7)
        self.farm.record(10.7)
        self.farm.observe(sv, self.img, 11.3)
        self.farm.observe(sv, self.img, 11.4)
        self.farm.record(11.4)

        # Ended screen (run 2/2) -> click 退出 and halt once screen clears.
        self.assertEqual(self.farm.observe(ev, self.img, 12.3).action, '')
        self.assertEqual(self.farm.completed, 2)
        click_done = self.farm.observe(ev, self.img, 12.4)
        self.assertEqual((click_done.action, click_done.point), ('click', (1058, 1316)))
        self.farm.record(12.4)
        self.assertEqual(self.farm.phase, 'exit_done')
        self.assertFalse(self.farm.halted)

        empty = _vision({})
        self.farm.observe(empty, self.img, 13.5)
        self.assertTrue(self.farm.halted)

    def test_timeouts_halt_cleanly(self):
        for phase, deadline in (
            ('esc', PAUSE_EXIT_DEADLINE),
            ('exit_fight', DIALOG_DEADLINE),
            ('confirm_settle', LOAD_DEADLINE),
            ('retry', LOAD_DEADLINE),
        ):
            farm = SingleRoomFarm()
            farm.phase = phase
            farm.deadline = deadline
            seen = farm.observe(_vision({}), self.img, deadline + 0.1)
            self.assertTrue(farm.halted)
            self.assertIn('已停止', seen.label)

    def test_hotel_triggers_farm_at_doors_and_skips_chest(self):
        hotel = Hotel()
        cfg = dict(
            DEFAULTS,
            hotel=True,
            hotel_start=True,
            hotel_route=True,
            hotel_single_room=True,
            hotel_single_room_runs=3,
            hotel_claim=True,
        )
        img = np.zeros((720, 1280, 3), np.uint8)
        with (
            patch('hotel.room_objective', return_value='doors'),
            patch('hotel.timed_battle', return_value=''),
            patch('hotel.at_checkout', return_value=False),
            patch('hotel.defeat_page', return_value=False),
            patch('hotel.door_objective', return_value=False),
            patch('daily_vision.has', return_value=False),
            patch('daily_vision.prompt', return_value=False),
            patch.object(hotel.chest, 'observe') as chest_obs,
            patch.object(hotel.route, 'observe') as route_obs,
        ):
            s1 = hotel.observe(img, None, _vision({}), cfg, 1.0)
            self.assertEqual(s1.action, '')
            s2 = hotel.observe(img, None, _vision({}), cfg, 1.1)
            self.assertEqual(s2.action, 'menu')
            hotel.record(s2, 1.1)
            self.assertEqual(hotel.farm.phase, 'esc')
            chest_obs.assert_not_called()
            route_obs.assert_not_called()

    def test_hotel_retry_transitions_to_new_card_screen(self):
        hotel = Hotel()
        hotel.farm.phase = 'retry'
        hotel.farm.completed = 1
        hotel.farm.target = 3
        hotel.farm.deadline = 100.0
        cfg = dict(
            DEFAULTS,
            hotel=True,
            hotel_start=True,
            hotel_route=True,
            hotel_single_room=True,
            hotel_single_room_runs=3,
        )
        img = np.zeros((720, 1280, 3), np.uint8)
        with (
            patch('hotel.room_objective', return_value='cards'),
            patch('hotel.at_checkout', return_value=False),
            patch('hotel.defeat_page', return_value=False),
            patch('daily_vision.has', return_value=False),
            patch('daily_vision.prompt', return_value=False),
            patch('hotel.Route') as route_cls,
        ):
            route_cls.return_value.observe.return_value=None
            hotel.observe(img, None, _vision({}), cfg, 2.0)
            self.assertEqual(hotel.farm.phase, '')
            route_cls.assert_called_once()
            route_cls.return_value.observe.assert_called_once()

    def test_worker_dispatches_farm_esc_after_slow_ocr_frame(self):
        from worker import Worker
        pic = np.zeros((720, 1280, 3), np.uint8)
        clock = iter([1.0, 1.6, 1.6, 1.6, 1.6, 1.6])
        worker = Worker()
        worker.configure(dict(DEFAULTS, hotel=True, hotel_start=True, hotel_route=True,
                              hotel_single_room=True, hotel_single_room_runs=2,
                              background=False), True)
        from vision import Seen
        seen_esc = Seen('希尔伯特旅馆 · 单间速刷 0/2 · 打开暂停菜单', 'menu')
        ticks = iter([False, True])
        real_hotel = Hotel()
        real_hotel.farm.last = ('esc', (0, 0))
        real_hotel.stage = 'doors'
        with (
            patch('worker.CLOCK', side_effect=lambda: next(clock, 1.6)),
            patch('worker.Capture') as cam, patch('worker.Vision'), patch('worker.w') as win,
            patch('worker.is_game', return_value=True), patch('worker.locate', return_value=1),
            patch('worker.read_only', return_value=False), patch('worker.perform', return_value=True) as fg,
            patch('worker.background_input'), patch('worker.Guard.observe', return_value=None),
            patch('worker.verified_this_run', return_value=True),
            patch.object(worker.exit, 'wait', side_effect=lambda _: next(ticks, True)),
            patch('worker.Hotel', return_value=real_hotel),
            patch.object(real_hotel, 'observe', return_value=seen_esc),
            patch.object(real_hotel, 'record'),
        ):
            win.GetForegroundWindow.return_value = 1
            win.IsIconic.return_value = False
            cam.return_value.grab.return_value = pic
            worker.loop()
            fg.assert_called_once()
            self.assertEqual(fg.call_args.args[1], 'menu')

    def test_hotel_pause_allowlists_farm_esc_only_when_enabled(self):
        from actions import hotel_pause
        from hotel_farm import FARM_PAUSE_LABEL
        from vision import Seen
        seen = Seen(FARM_PAUSE_LABEL, 'menu')
        base = dict(DEFAULTS, hotel=True, hotel_start=True, hotel_route=True)
        self.assertFalse(hotel_pause('menu', seen, base))
        self.assertTrue(hotel_pause('menu', seen, dict(base, hotel_single_room=True)))
        self.assertFalse(hotel_pause('click', seen, dict(base, hotel_single_room=True)))
        self.assertFalse(hotel_pause('menu', Seen('希尔伯特旅馆 · 其他', 'menu'), dict(base, hotel_single_room=True)))
