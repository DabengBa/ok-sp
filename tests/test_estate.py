"""Daily estate dispatch tests. Device input is mocked throughout."""
import unittest
from unittest.mock import Mock,patch,call
import cv2
import numpy as np
import daily_vision as dv
from daily import Ledger,Route


def draw(*keys):
    g=np.zeros((720,1280),np.uint8)
    for key in keys:
        x,y=dv.T['xy_'+key]
        t=dv.T[key]
        h,w=t.shape
        g[y:y+h,x:x+w]=t
    return cv2.cvtColor(g,cv2.COLOR_GRAY2BGR)


class EstateTest(unittest.TestCase):
    def test_known_but_ineligible_list_skips_once_without_replaying_dispatch(self):
        from daily import ObservationTimeout
        city=draw('estate_city','estate_icon','home')
        full=draw('estate_title','estate_tab','home','estate_offer','estate_full')
        full[87:111,44:72]=200
        self.assertEqual(dv.navigation(full),'estate_list')
        for page,skip in ((full,True),(draw(),False)):
            r=Mock(free=0,epoch=1,shape=(720,1280))
            r.reader.words.return_value=[]
            images=iter([city,city]+[page]*150)
            now=[0.]
            def grab():
                r.stamp=now[0]
                return next(images)
            r.frame.side_effect=grab
            r.wait.side_effect=lambda delay:now.__setitem__(0,now[0]+delay)
            r.stable.side_effect=lambda *args,**kw:Route._read_stable(r,*args,**kw)
            with patch('daily.clock',side_effect=lambda:now[0]):
                if skip:
                    Route.estate(r,'estate_city')
                    r.home.assert_called_once()
                    self.assertIn('跳过',r.note.call_args.args[0])
                else:
                    with self.assertRaises(ObservationTimeout):Route.estate(r,'estate_city')
                    r.home.assert_not_called()
            self.assertEqual([c.args[1] for c in r.send.call_args_list],[(1225,110)])
            self.assertEqual(r.free,0)

    def test_wide_assist_requires_aligned_page_counter_and_own_button(self):
        def overview(counter='estate_free',button='estate_offer'):
            image=draw()
            image[96:122,48:79]=180
            for key,x,y,scale in (('estate_title',77,47,1.09),('estate_tab',95,100,1.09),
                                  ('home',1151,27,1.09),(counter,1117,98,1.12),(button,1094,221,1.12)):
                t=cv2.resize(dv.T[key],None,fx=scale,fy=scale,interpolation=cv2.INTER_CUBIC)
                image[y:y+t.shape[0],x:x+t.shape[1]]=t[:,:,None]
            return image
        image=overview()
        self.assertEqual(dv.navigation(image),'estate_list')
        reader=Mock()
        empty=[('协助上限：0/1',1169,111)]
        offer=[('协助',1116,236)]
        reader.words.side_effect=[empty,offer,[]]
        self.assertEqual(dv.estate_action(image,reader),('offer',1116,235))
        self.assertIsNone(dv.estate_action(image,reader,started=True))
        for counter,buttons,bottom in (
                ([],offer,[]),([('协助上限：1/1',1169,111)],offer,[]),
                (empty,[('领取',1116,236)],[]),(empty,[('协助',1131,214)],[]),
                (empty,offer*2,[]),(empty,offer,[('一键协助',611,572)]),
                (empty,[('召回',1116,236)],[]),(empty,offer,[('支付',641,621)])):
            reader.words.side_effect=[counter,buttons,bottom]
            self.assertIsNone(dv.estate_action(image,reader))
        reader.words.reset_mock()
        self.assertEqual(dv.estate_action(overview('estate_full'),reader),('manual',0,0))
        self.assertEqual(dv.estate_action(overview('estate_full','estate_recall'),reader),('busy',0,0))
        for left,top,right,bottom in ((69,40,169,80),(86,89,154,137),(1142,18,1200,77),(48,96,79,122)):
            broken=image.copy()
            broken[top:bottom,left:right]=0
            self.assertIsNone(dv.estate_action(broken,reader))
        reader.words.assert_not_called()

    def test_opt_in_and_order(self):
        self.assertFalse(dv.Plan().estate)
        plan=dv.Plan(launch=False,estate=True,rewards=False)
        r=Mock(plan=plan,book=Ledger(plan),free=0)
        r.page.return_value='estate_list'
        Route.execute(r)
        r.estate.assert_called_once_with('estate_list')
        r.setup.assert_not_called()
        r.gifts.assert_not_called()
        r.battle_pass.assert_not_called()
        self.assertEqual(r.book.confirmed,0)
        r=Mock(plan=dv.Plan(estate=True),book=Ledger(dv.Plan(estate=True)),free=0)
        r.page.return_value='world'
        Route.execute(r)
        self.assertEqual([c[0] for c in r.method_calls if c[0] in ('estate','events','stages','gifts','battle_pass')],
                         ['estate','gifts','battle_pass','stages'])

    def test_takeover_normalizes_start_page_before_training(self):
        plan=dv.Plan(estate=True,budget=210)
        for state in ('estate_list','estate_city','menu','training','roam','todo'):
            r=Mock(plan=plan,book=Ledger(plan),free=0)
            r.page.return_value=state
            r.payout.return_value=False
            Route.execute(r)
            before=[] if state in ('training','roam','todo') else ['home','setup']
            self.assertEqual([c[0] for c in r.method_calls if c[0] not in ('page','note','attack.release','cam.close')],
                             before+['select','enter','battle','payout','estate','gifts','battle_pass','stages'])
            r.estate.assert_called_once_with('world')

    def test_exact_action_and_region(self):
        f=dv.estate_choice
        for s in ('一键派遣','再次派遣','一键协助','再次协助','重新派遣'):
            self.assertEqual(f([(s,932,651)],False,True)[0],'repeat')
        for s in ('召回','花费10再次派遣','取消派遣','领取地产收益','确认','再次挑战','流动沙龙'):
            self.assertIsNone(f([(s,932,651)]))
        for rows in ([('领取',288,51)],[('再次派遣',624,170)],[('领取',1113,211),('召回',1113,351)],
                     [('再次派遣',812,635),('加速',545,650)],[('领取',1100,211),('领取',1122,626)]):
            self.assertIsNone(f(rows))
        self.assertEqual(f([('领取',1125,211)])[0],'collect')
        self.assertIsNone(f([('领取',1125,211)],False))
        self.assertIsNone(f([('领取',1125,211)],True,True))

    def test_timed_income_precedes_right_side_and_retries_if_still_visible(self):
        a=draw('estate_city','estate_bright_home','estate_income','estate_done')
        settled=draw('estate_city','estate_bright_home','estate_done')
        self.assertEqual(dv.navigation(a),'estate_city')
        self.assertEqual(dv.estate_action(a,Mock()),('income',237,76))
        self.assertEqual(dv.estate_action(a,Mock(),income_pending=True),('income',237,76))
        self.assertEqual(dv.estate_action(settled,Mock(),income_pending=True),('open',1225,110))
        self.assertIsNone(dv.estate_action(draw('estate_income','estate_city','estate_bright_home'),Mock()))
        self.assertIsNone(dv.estate_action(draw('got','dismiss'),Mock()))
        r=Mock(free=0)
        busy=draw('estate_title','estate_tab','home','estate_recall')
        busy[87:111,44:72]=200
        images=iter([a,draw('got','dismiss'),settled,busy])
        r.stable.side_effect=lambda read,*args,**kw:read(next(images))
        Route.estate(r,'estate_city')
        self.assertEqual([c.args[1] for c in r.send.call_args_list],[(237,76),(640,661),(1225,110)])
        self.assertEqual(r.free,1)

    def test_direct_report_button_and_verification(self):
        r=Mock(free=0)
        r.reader.words.return_value=[('滨河公园',394,206)]
        report=draw('estate_report','estate_close','estate_again')
        city=draw('estate_city','estate_icon','estate_income','home')
        settled=draw('estate_city','estate_icon','home')
        busy=draw('estate_title','estate_tab','home','estate_recall')
        busy[87:111,44:72]=200
        self.assertIsNone(dv.estate_action(draw('estate_report','estate_close'),r.reader))
        self.assertIsNone(dv.estate_action(report,r.reader,started=True))
        images=iter([report,city,settled,busy])
        r.stable.side_effect=lambda read,*args,**kw:read(next(images))
        Route.estate(r,'estate_report')
        self.assertEqual([c.args[1] for c in r.send.call_args_list],[(810,659),(237,76),(1225,110)])
        self.assertEqual(r.free,1)
        r.home.assert_called_once()
        r.reader.words.return_value=[('消耗',700,355)]
        self.assertEqual(dv.estate_action(report,r.reader),('manual',0,0))

    def test_busy_does_not_recall(self):
        a=draw('estate_title','estate_tab','home','estate_recall','estate_full')
        a[87:111,44:72]=200
        r=Mock()
        self.assertEqual(dv.estate_action(a,r),('busy',0,0))
        r.words.assert_not_called()
        a[85:111,44:72]=0
        self.assertIsNone(dv.estate_action(a,r))
        r.words.assert_not_called()

    def test_receipt_and_repeat(self):
        overview=draw('estate_title','estate_tab','home')
        overview[87:111,44:72]=199
        receipt=draw('got','dismiss')
        city=draw('estate_city','estate_icon','estate_income','home')
        settled=draw('estate_city','estate_icon','home')
        r=Mock(free=0)
        r.reader.words.side_effect=[[], [('一键领取',1134,666)],[],[('再次派遣',864,642)],[]]
        busy=draw('estate_title','estate_tab','home','estate_recall')
        frames=iter((city,receipt,settled,overview,receipt,busy))
        def stable(read,*_,**kw):
            a=next(frames)
            a[87:111,44:72]=199
            return read(a)
        r.stable.side_effect=stable
        Route.estate(r,'estate_list')
        self.assertEqual(r.free,2)
        self.assertEqual(r.send.call_args_list,[call('click',(237,76),.9),call('click',(640,661),.38),
                                               call('click',(1225,110),.38),call('click',(1134,666),.38),
                                               call('click',(864,642),.38)])
        self.assertEqual(r.home.call_count,2)
        r.menu.assert_called_once_with('estate')

    def test_only_continue_on_the_right_receipt(self):
        img=draw()
        reader=Mock()
        reader.words.side_effect=[[('协助完成',637,136)],[('一键派遣',877,632)],[]]
        self.assertIsNone(dv.estate_action(img,reader))
        reader.words.assert_not_called()
        self.assertEqual(dv.estate_action(img,reader,True),('repeat',876,630))
        reader.words.side_effect=[[('协助奖励',641,138)],[('再次派遣',850,603)],[('消耗 50',422,340)]]
        self.assertEqual(dv.estate_action(img,reader,True),('manual',0,0))

    def test_never_repeat_a_pending_click(self):
        r=Mock(free=0)
        def stable(read,*_,**kw):
            action=read(None)
            if not action:raise RuntimeError('no new state')
            return action
        r.stable.side_effect=stable
        with patch('daily.dv.estate_action',return_value=('collect',1128,210)):
            with self.assertRaises(RuntimeError):Route.estate(r,'estate_list')
        r.send.assert_called_once()
        self.assertEqual(r.free,0)

    def test_plain_offer_with_scaled_slot_counter(self):
        a=draw('estate_title','estate_tab','home','estate_offer')
        a[87:111,44:72]=200
        self.assertFalse(dv.has(dv.gray(a),'estate_free',.92))
        reader=Mock()
        for counter in ('协助上限：0/1','协助上限: 0 / 1'):
            reader.words.side_effect=[[],[('协助',1131,213)],[(counter,1179,100)]]
            self.assertEqual(dv.estate_action(a,reader),('offer',1131,214))
        self.assertIsNone(dv.estate_choice([('协助',1131,213)]))
        self.assertIsNone(dv.estate_choice([('协助',109,100)]))

    def test_assist_split_counter_must_be_unique_aligned_and_uncontradicted(self):
        a=draw('estate_title','estate_tab','home','estate_offer','estate_free')
        a[87:111,44:72]=200
        reader=Mock()
        split=[('0/1',1215,101),('协助上限：',1151,100)]
        for counter,ok in ((split,True),([('1/1',1215,101),split[1]],False),
                           ([('协助上限：0/1',1179,152)],False),
                           ([('0/1',1215,114),split[1]],False),(split+split,False)):
            reader.words.side_effect=[[],[('协助',1131,213)],counter]
            self.assertEqual(dv.estate_action(a,reader),('offer',1131,214) if ok else None)
        for left,right in (('召','回'),('消','耗'),('付','费'),('确','认')):
            reader.words.side_effect=[[(left,600,582),(right,629,582)],[('协助',1131,213)],split]
            self.assertEqual(dv.estate_action(a,reader),('manual',0,0))
        full=draw('estate_title','estate_tab','home','estate_offer','estate_full')
        full[87:111,44:72]=200
        reader.words.side_effect=[[],[('协助',1131,213)],split]
        self.assertIsNone(dv.estate_action(full,reader))

    def test_offer_rechecked_before_dispatch_never_turns_into_recall(self):
        from daily_roam import ReviewRequired
        for fresh in [('busy',0,0),('collect',1130,212),None,('offer',1131,214)]:
            r=Mock(free=0,epoch=1)
            r.stable.side_effect=[('offer',1131,214),RuntimeError('stop after roster')]
            with patch.object(dv,'estate_action',return_value=fresh):
                if fresh==('offer',1131,214):
                    with self.assertRaisesRegex(RuntimeError,'stop after roster'):Route.estate(r,'estate_team')
                    r.send.assert_called_once_with('click',(1131,214),.38)
                else:
                    with self.assertRaises(ReviewRequired):Route.estate(r,'estate_team')
                    r.send.assert_not_called()
            self.assertEqual(r.free,0)

    def test_plain_offer_does_not_bypass_verification(self):
        a=draw('estate_title','estate_tab','home','estate_offer')
        a[87:111,44:72]=200
        reader=Mock()
        button=('协助',1131,213)
        limit=('协助上限：0/1',1179,100)
        for row,cap in (([('协助',109,100)],[limit]),([button,button],[limit]),
                        ([button],[]),([button],[('协助上限：1/1',1179,100)]),
                        ([button],[('协助上限：0/10',1179,100)]),
                        ([button],[limit,('消耗',1100,100)])):
            reader.words.side_effect=[[],row,cap]
            self.assertIsNone(dv.estate_action(a,reader))
        for kwargs in ({'started':True},{'income_pending':True}):
            reader.words.side_effect=[[],[button],[limit]]
            self.assertIsNone(dv.estate_action(a,reader,**kwargs))
        for label,op in (('召回','busy'),('消耗','manual')):
            reader.words.side_effect=[[(label,1075,605)],[button],[limit]]
            self.assertEqual(dv.estate_action(a,reader),(op,0,0))
        for frame in (a.copy(),draw('estate_title','estate_tab','home')):
            frame[87:111,44:72]=200
            if dv.has(dv.gray(frame),'estate_offer',.79):frame[202:227,1068:1100]=200
            reader.words.side_effect=[[],[button],[limit]]
            self.assertIsNone(dv.estate_action(frame,reader))

    def test_income_falls_back_to_ocr_when_template_misses(self):
        city=draw('estate_city','estate_icon','home')
        reader=Mock()
        reader.words.return_value=[('当前可领取',230,72)]
        self.assertEqual(dv.estate_action(city,reader),('income',237,76))
        reader.words.return_value=[('协助',230,72)]
        self.assertEqual(dv.estate_action(city,reader),('open',1225,110))

    def test_estate_list_start_returns_to_city_for_income(self):
        r=Mock(free=0)
        city=draw('estate_city','estate_icon','estate_income','home')
        settled=draw('estate_city','estate_icon','home')
        busy=draw('estate_title','estate_tab','home','estate_recall')
        busy[87:111,44:72]=200
        images=iter([city,draw('got','dismiss'),settled,busy])
        r.stable.side_effect=lambda read,*args,**kw:read(next(images))
        Route.estate(r,'estate_list')
        r.menu.assert_called_once_with('estate')
        self.assertEqual(r.home.call_count,2)
        self.assertEqual([c.args[1] for c in r.send.call_args_list],[(237,76),(640,661),(1225,110)])
        self.assertEqual(r.free,1)

    def test_unclaimed_income_is_retried_then_counted_without_receipt(self):
        r=Mock(free=0)
        city=draw('estate_city','estate_icon','estate_income','home')
        settled=draw('estate_city','estate_icon','home')
        busy=draw('estate_title','estate_tab','home','estate_recall')
        busy[87:111,44:72]=200
        images=iter([city,city,settled,busy])
        r.stable.side_effect=lambda read,*args,**kw:read(next(images))
        Route.estate(r,'estate_city')
        self.assertEqual([c.args[1] for c in r.send.call_args_list],[(237,76),(237,76),(1225,110)])
        self.assertEqual(r.free,1)
        r.home.assert_called_once()

    def test_income_stops_after_two_unconfirmed_clicks(self):
        r=Mock(free=0)
        city=draw('estate_city','estate_icon','estate_income','home')
        r.stable.side_effect=lambda read,*args,**kw:read(city)
        with self.assertRaisesRegex(RuntimeError,'已两次点击左上角地产收益'):
            Route.estate(r,'estate_city')
        self.assertEqual(len(r.send.call_args_list),2)
        self.assertEqual(r.free,0)

    def test_busy_after_team_dispatch_makes_one_income_pass(self):
        r=Mock(free=0)
        r.reader.words.return_value=[('滨河公园',394,206)]
        report=draw('estate_report','estate_close','estate_again')
        city=draw('estate_city','estate_icon','estate_income','home')
        settled=draw('estate_city','estate_icon','home')
        busy=draw('estate_title','estate_tab','home','estate_recall')
        busy[87:111,44:72]=200
        images=iter([report,busy,city,draw('got','dismiss'),settled,busy])
        r.stable.side_effect=lambda read,*args,**kw:read(next(images))
        Route.estate(r,'estate_report')
        self.assertEqual([c.args[1] for c in r.send.call_args_list],
                         [(810,659),(237,76),(640,661)])
        self.assertEqual(r.menu.call_count,1)
        self.assertEqual(r.home.call_count,2)
        self.assertEqual(r.free,1)
