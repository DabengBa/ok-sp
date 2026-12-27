"""Offline checks for the runtime-only managed child-session switch."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import managed_session as ms


def request(**kwargs):
    values=dict(task='daily',exit=True,headless=False,check_config=False)
    values.update(kwargs)
    return SimpleNamespace(**values)


class FakePanel:
    def __init__(self,child_mode=True):
        self.child_mode=child_mode
        self.child_control=Mock()
        self.saved_config=None

    def save_config(self):
        self.saved_config=ms.persisted_child_mode(self)
        return self.saved_config


class DetectionTests(unittest.TestCase):
    def api(self,**values):
        api=Mock()
        api.in_child_session.return_value=values.get('detected',(True,'child'))
        api.current_session_id.return_value=values.get('session',2)
        api.session_state.return_value=values.get('state','Active')
        if 'error' in values:api.in_child_session.side_effect=values['error']
        if 'state_error' in values:api.session_state.side_effect=values['state_error']
        return api

    def test_only_active_child_session_is_confirmed(self):
        self.assertTrue(ms.active_child_session(self.api()))
        self.assertTrue(ms.active_child_session(self.api(detected=True)))
        for values in (
            dict(detected=(False,'console')),
            dict(detected=(False,'remote')),
            dict(detected=(False,'rdp')),
            dict(detected=(None,'unknown')),
            dict(detected=('yes','child')),
            dict(detected=()),
            dict(detected=1),
            dict(error=PermissionError('denied')),
            dict(session=0),
            dict(session=True),
            dict(session=None),
            dict(state='Disconnected'),
            dict(state=None),
            dict(state_error=PermissionError('denied')),
        ):
            with self.subTest(values=values):
                self.assertFalse(ms.active_child_session(self.api(**values)))

    def test_default_api_lookup_is_guarded(self):
        api=self.api()
        with patch('child_desktop.windows',return_value=api):
            self.assertTrue(ms.active_child_session())
        with patch('child_desktop.windows',side_effect=ImportError('missing')):
            self.assertFalse(ms.active_child_session())


class SwitchTests(unittest.TestCase):
    def test_explicit_manager_cli_in_active_child_switches_runtime_only(self):
        for args in (
            request(),
            request(headless=True),
            request(exit=False,headless=False,task='coffee'),
        ):
            with self.subTest(args=args):
                panel=FakePanel(True)
                api=Mock()
                api.in_child_session.return_value=(True,'child')
                api.current_session_id.return_value=2
                api.session_state.return_value='Active'
                self.assertTrue(ms.run_managed(panel,args,api=api))
                self.assertFalse(panel.child_mode)
                self.assertIs(panel.saved_child_mode,True)
                self.assertTrue(ms.persisted_child_mode(panel))
                self.assertTrue(panel.save_config())
                self.assertIs(panel.saved_config,True)
                panel.child_control.start.assert_not_called()
                self.assertTrue(ms.restore(panel))
                self.assertTrue(panel.child_mode)
                self.assertFalse(hasattr(panel,'saved_child_mode'))
                self.assertTrue(ms.persisted_child_mode(panel))
                self.assertFalse(ms.restore(panel))

    def test_non_child_unknown_and_check_config_never_switch_or_fallback(self):
        cases=(
            ('check_config',request(check_config=True),dict(detected=(True,'child'))),
            ('missing_request',None,dict(detected=(True,'child'))),
            ('missing_task',SimpleNamespace(check_config=False),dict(detected=(True,'child'))),
            ('main_desktop',request(),dict(detected=(False,'console'))),
            ('rdp',request(),dict(detected=(False,'remote'))),
            ('unknown',request(),dict(detected=(None,'unknown'))),
            ('permission',request(),dict(error=PermissionError('denied'))),
            ('inactive',request(),dict(detected=(True,'child'),state='Disconnected')),
            ('bad_session',request(),dict(detected=(True,'child'),session=0)),
        )
        for name,args,values in cases:
            with self.subTest(name=name):
                panel=FakePanel(True)
                api=Mock()
                api.in_child_session.return_value=values.get('detected',(True,'child'))
                api.current_session_id.return_value=values.get('session',2)
                api.session_state.return_value=values.get('state','Active')
                if 'error' in values:api.in_child_session.side_effect=values['error']
                self.assertFalse(ms.run_managed(panel,args,api=api))
                self.assertTrue(panel.child_mode)
                self.assertFalse(hasattr(panel,'saved_child_mode'))
                self.assertTrue(panel.save_config())
                self.assertIs(panel.saved_config,True)
                panel.child_control.start.assert_not_called()

    def test_disabled_child_mode_is_not_enabled_or_changed(self):
        panel=FakePanel(False)
        api=Mock()
        api.in_child_session.return_value=(True,'child')
        api.current_session_id.return_value=2
        api.session_state.return_value='Active'
        self.assertFalse(ms.run_managed(panel,request(),api=api))
        self.assertFalse(panel.child_mode)
        self.assertFalse(hasattr(panel,'saved_child_mode'))
        self.assertFalse(panel.save_config())


if __name__=='__main__':
    unittest.main()
