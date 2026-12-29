import unittest
from unittest.mock import patch,Mock
import numpy as np
from hotel import Hotel
from hotel_resume import DoorRecovery, pause_choice, renew
from actions import DEFAULTS


class RecoveryTests(unittest.TestCase):
    def test_bright_wall_needs_fraction_exit_and_exact_door_objective(self):
        from hotel import room_objective
        rows={20:[('9/12',56,111),('辉煌罗月层级难度Ⅳ',104,171)],33:[('选择一扇门进入下一房间',128,203)]}
        self.v.words.side_effect=lambda img,x,*args:rows.get(x,[])
        scores={'progress':.846,'exit':.808,'doors':.792,'level':.579}
        with patch('hotel.score',side_effect=lambda g,k:scores.get(k,0)),patch('hotel.timed_battle',return_value=''):
            self.assertEqual(room_objective(None,self.v,self.img),'doors')
            rows[33]=[]
            self.assertEqual(room_objective(None,self.v,self.img),'')

    def test_sconce_glare_behind_esc_and_progress_allows_low_progress_score(self):
        from hotel import room_objective
        g=np.zeros((720,1280),np.uint8)
        g[20:50,20:50]=243
        rows={
            (20,89,235,226):[('11/12',55,111),('辉煌岁月层级难度Ⅲ',105,171),('选择一扇门进入下一房间',125,203)],
            (20,20,245,70):[('Esc',42,45)],
            (33,185,216,222):[('选择一扇门进入下一房间',125,203)],
        }
        self.v.words.side_effect=lambda img,x,y,r,b,*args:rows.get((x,y,r,b),[])
        scores={'exit':.484,'progress':.491,'level':.612,'doors':.567}
        with patch('hotel.room',return_value=''),patch('hotel.score',side_effect=lambda g,k:scores.get(k,0)), \
                patch('hotel.timed_battle',return_value=''):
            self.assertEqual(room_objective(g,self.v,self.img),'doors')
            # Without Esc OCR proof or without sconce glare, must still be rejected.
            rows[(20,20,245,70)]=[]
            self.assertEqual(room_objective(g,self.v,self.img),'')
            rows[(20,20,245,70)]=[('Esc',42,45)]
            g[20:50,20:50]=100
            self.assertEqual(room_objective(g,self.v,self.img),'')

    def test_door_objective_allows_single_crest_covered_char_with_strong_hud(self):
        from hotel import door_objective
        g=np.zeros((720,1280),np.uint8)
        scores={'doors':.572,'exit':.968,'progress':.928,'level':.797}
        with patch('hotel.score',side_effect=lambda g,k:scores.get(k,0)),patch('hotel.timed_battle',return_value=''):
            for line in ('选择一扇门进下一房间','选择一扇门进天下一房间','选择一扇门进一房间'):
                self.v.words.side_effect=None
                self.v.words.return_value=[(line,128,203)]
                self.assertTrue(door_objective(self.v,self.img,g))
            # Unrelated text or weak HUD anchors must still be rejected.
            scores['progress']=.50
            self.v.words.return_value=[('选择一扇门进下一房间',128,203)]
            self.assertFalse(door_objective(self.v,self.img,g))
            scores['progress']=.928
            self.v.words.return_value=[('选择其他进入下一房间',128,203)]
            self.assertFalse(door_objective(self.v,self.img,g))

    def test_lobby_exact_door_caption_returns_doors_without_extra_ocr(self):
        from hotel import room_objective
        calls=[]
        def read(img,x,*args):
            calls.append(x)
            return [('选择一扇门进入下一房间',125,204)] if x==32 else []
        self.v.words.side_effect=read
        with patch('hotel.room',return_value='lobby'),patch('hotel.timed_battle',return_value=''), \
                patch('hotel.score',side_effect=lambda g,k:.65 if k=='doors' else 0):
            self.assertEqual(room_objective(None,self.v,self.img),'doors')
        self.assertEqual(calls,[32])

    def test_embers_low_progress_door_hud_uses_ocr_instead_of_timed_battle(self):
        from hotel import room_objective
        rows={20:[('6/12',55,111),('640',85,151),('辉煌岁月层级难度IV',103,171),
                  ('选择一扇门进入下一房间',128,204)],
              33:[('选择一扇门进入下一房间',128,204)]}
        self.v.words.side_effect=lambda img,x,*args:rows.get(x,[])
        scores={'progress':.69,'level':.75,'exit':.80,'doors':.56}
        with patch('hotel.score',side_effect=lambda g,k:scores.get(k,0)),patch('hotel.timed_battle',return_value=''):
            # Frame measured from the 23:29 recording: progress template .69
            # hides the door objective, leaving Hotel on "等待限时战斗".
            self.assertEqual(room_objective(None,self.v,self.img),'doors')
            rows[33]=[]
            self.assertEqual(room_objective(None,self.v,self.img),'')
            rows[33]=[('选择一扇门进入下一房间',128,204)]
            rows[20][0]=('12/8',55,111)
            self.assertEqual(room_objective(None,self.v,self.img),'')
            rows[20][0]=('6/12',55,111)
            scores['exit']=.50
            self.v.words.reset_mock()
            self.assertEqual(room_objective(None,self.v,self.img),'')
            self.v.words.assert_not_called()
            scores['exit']=.80
            rows[20]=rows[20][:2]
            self.assertEqual(room_objective(None,self.v,self.img),'')
        with patch('hotel.score',side_effect=lambda g,k:scores.get(k,0)),patch('hotel.timed_battle',return_value='normal'):
            rows[20]=[('6/12',55,111),('640',85,151),('辉煌岁月层级难度IV',103,171),
                      ('选择一扇门进入下一房间',128,204)]
            self.assertEqual(room_objective(None,self.v,self.img),'')

    def test_weekly_overlay_dismissed_once_without_losing_saved_room(self):
        r=DoorRecovery()
        r.phase,r.floor,r.context,r.deadline='save',9,self.context,60
        rows={345:[('每周报酬',452,231)]+[(str(i*500),292+100*i,275) for i in range(1,7)],
              994:[('功绩进度',1070,505)]}
        self.v.words.side_effect=lambda img,x,*args:rows.get(x,[])
        def see(t):return r.observe(self.v,self.img,None,'',t)
        self.assertFalse(see(1).action)
        self.assertEqual(see(2).point,(1280,1154))
        self.assertTrue(r.still_valid(self.v,self.img))
        rows[345].pop()
        self.assertFalse(r.still_valid(self.v,self.img))
        rows[345].append(('3000',892,275))
        r.record(2)
        self.assertEqual((r.phase,r.floor,r.context),('save',9,self.context))
        self.assertFalse(see(4).action)
        self.assertTrue(r.halted)

    def test_at_desk_accepts_weekly_overlay_but_rejects_world_or_empty(self):
        import hotel_entry
        rows={25:[],
              345:[('每周报酬',452,231)]+[(str(i*500),292+100*i,275) for i in range(1,7)],
              994:[('功绩进度',1070,505)]}
        self.v.words.side_effect=lambda img,x,*args:rows.get(x,[])
        with patch.object(hotel_entry.dv,'navigation',return_value=''):
            self.assertTrue(hotel_entry.at_desk(self.img,self.v))
        with patch.object(hotel_entry.dv,'navigation',return_value='world'):
            self.assertIsNone(hotel_entry.at_desk(self.img,self.v))
        rows[345].pop()
        with patch.object(hotel_entry.dv,'navigation',return_value=''):
            self.assertIsNone(hotel_entry.at_desk(self.img,self.v))

    def test_room_doors_accepts_1080p_supply_corridor_scores_safely(self):
        from hotel import room
        base={'result':0.,'trophies':0.,'cards':0.,'gift':0.,'shop':0.,'buy':0.,
              'doors':.61,'progress':.91,'level':.71,'exit':.95,'start_goal':.20,'key':.30}
        with patch('hotel.score',side_effect=lambda g,k:base[k]),patch('hotel.timed_battle',return_value=''):
            self.assertEqual(room(self.img),'doors')
        with patch('hotel.score',side_effect=lambda g,k:0.45 if k=='start_goal' else base[k]), \
             patch('hotel.timed_battle',return_value=''):
            self.assertEqual(room(self.img),'lobby')
        with patch('hotel.score',side_effect=lambda g,k:base[k]),patch('hotel.timed_battle',return_value='0/3'):
            self.assertEqual(room(self.img),'lobby')

    def test_room_objective_sconce_doors_accepts_glare_washed_threshold_frame(self):
        from hotel import room_objective
        g=np.zeros((720,1280),np.uint8)
        g[30:40,30:40]=234
        scores={'result':0.,'trophies':0.,'cards':0.,'gift':0.,'shop':0.,'buy':0.,
                'doors':.458,'progress':.751,'level':.640,'exit':.701,'start_goal':.15,'key':.223}
        def words(img,x,*args):
            if x==20 and args[0]==89:return [('3/8',50,110),('辉煌岁月层级难度I',105,170),('选择一扇门进入下一房间',126,203)]
            if x==20 and args[0]==20:return [('Esc',48,62)]
            if x in (32,33):return [('选择一扇门进入下一房间',126,203)]
            return []
        self.v.words.side_effect=words
        with patch('hotel.score',side_effect=lambda _g,k:scores[k]),patch('hotel.timed_battle',return_value=''):
            self.assertEqual(room_objective(g,self.v,self.img),'doors')
        scores['doors']=.44
        with patch('hotel.score',side_effect=lambda _g,k:scores[k]),patch('hotel.timed_battle',return_value=''):
            self.assertEqual(room_objective(g,self.v,self.img),'')
        # Glare-washed point-blank open door (exit=0.447, progress=0.445, level=0.613, doors=0.564)
        scores.update({'doors':.564,'progress':.445,'level':.613,'exit':.447})
        with patch('hotel.score',side_effect=lambda _g,k:scores[k]),patch('hotel.timed_battle',return_value=''):
            self.assertEqual(room_objective(g,self.v,self.img),'doors')
        scores['progress']=.39
        with patch('hotel.score',side_effect=lambda _g,k:scores[k]),patch('hotel.timed_battle',return_value=''):
            self.assertEqual(room_objective(g,self.v,self.img),'')
        from hotel import room_takeover_candidate
        scores.update({'doors':.564,'progress':.445,'level':.613,'exit':.447})
        with patch('hotel.score',side_effect=lambda _g,k:scores[k]),patch('hotel.timed_battle',return_value=''):
            self.assertTrue(room_takeover_candidate(g))
        scores['progress']=.39
        with patch('hotel.score',side_effect=lambda _g,k:scores[k]),patch('hotel.timed_battle',return_value=''):
            self.assertFalse(room_takeover_candidate(g))
        scores['progress']=.445
        g[30:40,30:40]=100
        with patch('hotel.score',side_effect=lambda _g,k:scores[k]),patch('hotel.timed_battle',return_value=''):
            self.assertFalse(room_takeover_candidate(g))
        # Strong-progress supply door glare (3/8 t390s: doors=0.412, progress=0.804, level=0.568, exit=0.730)
        g[30:40,30:40]=235
        scores.update({'doors':.412,'progress':.804,'level':.568,'exit':.730})
        with patch('hotel.score',side_effect=lambda _g,k:scores[k]),patch('hotel.timed_battle',return_value=''):
            self.assertTrue(room_takeover_candidate(g))
            self.assertEqual(room_objective(g,self.v,self.img),'doors')
        scores['doors']=.39
        with patch('hotel.score',side_effect=lambda _g,k:scores[k]),patch('hotel.timed_battle',return_value=''):
            self.assertFalse(room_takeover_candidate(g))
            self.assertEqual(room_objective(g,self.v,self.img),'')

    def test_at_checkout_accepts_glowing_exit_door_washed_hud(self):
        from hotel import at_checkout
        scores={'progress':.723,'exit':.955,'level':.611}
        with patch('hotel.score',side_effect=lambda _g,k:scores[k]), \
             patch('hotel.finish_objective',return_value=True):
            self.assertTrue(at_checkout('',None,self.v,self.img))
        scores['exit']=.80
        with patch('hotel.score',side_effect=lambda _g,k:scores[k]), \
             patch('hotel.finish_objective',return_value=True):
            self.assertFalse(at_checkout('',None,self.v,self.img))
        scores['exit']=.955
        with patch('hotel.score',side_effect=lambda _g,k:scores[k]), \
             patch('hotel.finish_objective',return_value=False):
            self.assertFalse(at_checkout('',None,self.v,self.img))

    def test_room_iii_requires_three_separate_stems_to_correct_ocr(self):
        from hotel_resume import room_context
        self.v.words.side_effect=None
        self.v.words.return_value=[('辉煌岁月层级难度II',110,171)]
        self.img[166:176,[160,165]]=220
        self.assertEqual(room_context(self.v,self.img)[1],2)
        self.img[166:176,169]=220
        self.assertEqual(room_context(self.v,self.img)[1],3)
        self.img[166:176,161:169]=220
        self.assertEqual(room_context(self.v,self.img)[1],2)

    def test_pause_choice_accepts_pipe_and_bracket_for_difficulty_i_with_one_stem(self):
        from hotel_resume import pause_choice
        img=np.zeros((720,1280,3),np.uint8)
        img[218:228,167:169]=220
        def words(im,x,y,*args):
            if x==18:return [('暂停中',116,63),('进度',57,125),('3/8',55,147)]
            if x==27:return [('辉煌岁月层级难度|',110,222)]
            if x==22:return [('继续',111,538),('保留进度',127,597),('退出战斗',127,656)]
            return []
        self.v.words.side_effect=words
        self.assertEqual(pause_choice(self.v,img,3,None),(('辉煌岁月层级',1),(127,597)))
        self.assertEqual(pause_choice(self.v,img,3,('辉煌岁月层级',1)),(('辉煌岁月层级',1),(127,597)))
        self.assertIsNone(pause_choice(self.v,img,3,('辉煌岁月层级',2)))
        img[218:228,171:173]=220
        self.assertIsNone(pause_choice(self.v,img,3,None))

    def test_room_and_pause_iii_accept_1080p_right_shifted_stems(self):
        from hotel_resume import room_context
        # Real 1080p HUD stems sit at x=163, 167-168, 172-173 (+3 px vs 1440p).
        self.v.words.side_effect=None
        self.v.words.return_value=[('辉煌岁月层级难度II',110,171)]
        self.img[166:176,[163,167,168]]=220
        self.assertEqual(room_context(self.v,self.img)[1],2)
        self.img[166:176,[172,173]]=220
        self.assertEqual(room_context(self.v,self.img)[1],3)
        # OCR misreads III as 川/山 against dark wallpaper; still requires three stems.
        for bad in ('川','山'):
            self.v.words.return_value=[('辉煌岁月层级难度'+bad,110,171)]
            self.assertEqual(room_context(self.v,self.img),('辉煌岁月层级',3))
        self.img[166:176,[172,173]]=0
        self.assertIsNone(room_context(self.v,self.img))
        self.img[166:176,[172,173]]=220
        # Real 1080p pause stems sit at x=169-170, 174-175, 179 (+2.5..3 px vs 1440p).
        # '度' right edge at x=159 must not fake a third stem for II.
        self.pause[-1]=('辉煌岁月层级难度II',112,223)
        self.v.words.side_effect=lambda img,x,*_: {18:self.pause,27:[self.pause[-1]]}.get(x,self.options)
        self.img[218:228,[159,169,170,174,175]]=210
        self.assertIsNone(pause_choice(self.v,self.img,2,('辉煌岁月层级',3)))
        self.img[218:228,179]=210
        self.assertEqual(pause_choice(self.v,self.img,2,('辉煌岁月层级',3)),(('辉煌岁月层级',3),(127,597)))

    def test_1080p_room_iii_after_renew_even_when_ocr_reads_quotes(self):
        from hotel_resume import room_context
        self.v.words.side_effect=None
        for suffix in ('"','川'):
            self.v.words.return_value=[('辉煌岁月层级难度'+suffix,111,172)]
            self.img[166:176,[163,167,168,172,173]]=218
            self.assertEqual(room_context(self.v,self.img),('辉煌岁月层级',3))
            self.img[166:176,172:174]=0
            self.assertIsNone(room_context(self.v,self.img))
        self.img[166:176,172:174]=218
        self.v.words.return_value=[('辉煌岁月层级难度IV',111,172)]
        self.assertEqual(room_context(self.v,self.img),('辉煌岁月层级',4))
        self.v.words.return_value.append(('辉煌岁月层级难度II',111,172))
        self.assertIsNone(room_context(self.v,self.img))

    def test_1080p_pause_iii_requires_three_stems_and_matching_room(self):
        ctx=('辉煌岁月层级',3)
        self.v.words.side_effect=lambda a,x,*args: (self.pause if x==18 else
            [('辉煌岁月层级难度II',111,222)] if x==27 else self.options)
        self.img[218:228,[169,170,174,175,179]]=210
        self.assertEqual(pause_choice(self.v,self.img,2,ctx),(ctx,(127,597)))
        self.assertIsNone(pause_choice(self.v,self.img,2,('辉煌岁月层级',2)))
        self.img[218:228,179]=0
        self.assertIsNone(pause_choice(self.v,self.img,2,ctx))

    def setUp(self):
        self.v=Mock()
        self.context=('辉煌岁月层级',4)
        self.pause=[('暂停中',117,63),('进度',55,125),('2/12',61,148),('辉煌岁月层级难度IV',109,222)]
        self.options=[('继续',112,538),('保留进度',127,597),('退出战斗',127,656)]
        self.v.words.side_effect=lambda img,x,*_: {18:self.pause,27:[self.pause[-1]]}.get(x,self.options)
        self.img=np.zeros((720,1280,3),np.uint8)
        self.cfg=dict(DEFAULTS,hotel=True,hotel_start=True,hotel_route=True)

    def test_read_difficulty_separately_from_progress(self):
        self.v.words.side_effect=lambda img,x,*_: {18:self.pause[:-1]+[('辉煌岁月层级难度V',109,222)],
                                                   27:[self.pause[-1]]}.get(x,self.options)
        self.assertEqual(pause_choice(self.v,self.img,2)[0],self.context)

    def test_three_strokes_on_1440p_pause_menu(self):
        def read(img,x,y,right,bottom,threshold,scale):
            if x==18:return self.pause[:-1]
            if x==27:
                numeral={2:'III',2.5:'"',3:'IIIII',3.5:'IIII'}[scale]
                return [('辉煌岁月层级难度'+numeral,115,222)]
            return self.options
        self.v.words.side_effect=read
        ctx=('辉煌岁月层级',3)
        self.img[218:228,[167,172,176]]=210
        self.assertEqual(pause_choice(self.v,self.img,2,ctx),(ctx,(127,597)))
        self.assertIsNone(pause_choice(self.v,self.img,2,self.context))

    def test_extra_ocr_stroke_cannot_authorize_wrong_room_or_pause_rank(self):
        from hotel_resume import room_context
        ctx=('辉煌岁月层级',3)
        self.pause[-1]=(ctx[0]+'难度III',109,222)
        self.img[166:176,[160,165]]=220
        self.img[218:228,[167,172]]=220
        rows={18:self.pause,24:self.pause[-1:],27:self.pause[-1:],22:self.options}
        self.v.words.side_effect=lambda img,x,*args:rows[x]
        self.assertIsNone(room_context(self.v,self.img))
        self.assertIsNone(pause_choice(self.v,self.img,2,ctx))
        self.assertIsNone(pause_choice(self.v,self.img,2,ctx,require_rank=True))
        rows[27]=[(ctx[0]+'难度',109,222)]
        self.assertIsNone(pause_choice(self.v,self.img,2,ctx))
        self.img[166:176,169]=self.img[218:228,176]=220
        self.assertEqual(room_context(self.v,self.img),ctx)
        self.assertEqual(pause_choice(self.v,self.img,2,ctx),(ctx,(127,597)))
        self.assertIsNone(pause_choice(self.v,self.img,2,ctx,require_rank=True))

    def test_1440p_extra_strokes_need_matching_header_and_registered_room(self):
        ctx=('辉煌岁月层级',3)
        self.pause[-1]=('辉煌岁月层级难度III',109,222)
        def read(img,x,y,right,bottom,threshold,scale):
            if x==18:return self.pause
            if x==27:
                numeral={2:'"',2.5:'IIII',3:'IIIII',3.5:'IIII'}[scale]
                return [('辉煌岁月层级难度'+numeral,115,222)]
            return self.options
        self.v.words.side_effect=read
        self.assertIsNone(pause_choice(self.v,self.img,2,ctx))
        self.img[218:228,[167,171,172,176]]=210
        self.assertEqual(pause_choice(self.v,self.img,2,ctx),(ctx,(127,597)))
        self.assertIsNone(pause_choice(self.v,self.img,3,ctx))
        self.assertIsNone(pause_choice(self.v,self.img,2,self.context))
        self.assertIsNone(pause_choice(self.v,self.img,2))
        normal=self.pause.copy()
        self.pause[-1]=('辉煌岁月层级难度"I',109,222)
        self.v.words.side_effect=lambda *a: normal if a[1]==18 and a[-1]==1.5 else read(*a)
        self.assertEqual(pause_choice(self.v,self.img,2,ctx),(ctx,(127,597)))
        self.v.words.side_effect=read
        self.assertIsNone(pause_choice(self.v,self.img,2,ctx))
        self.pause[-1]=('辉煌岁月层级难度IV',109,222)
        self.assertIsNone(pause_choice(self.v,self.img,2,ctx))

    def test_pause_rank_ii_only_corrected_with_three_stems(self):
        self.pause[-1]=('辉煌岁月层级难度II',110,222)
        self.img[218:228,[167,171,172]]=210
        ctx=('辉煌岁月层级',3)
        self.assertIsNone(pause_choice(self.v,self.img,2,ctx))
        self.img[218:228,176]=210
        self.assertEqual(pause_choice(self.v,self.img,2,ctx),(ctx,(127,597)))
        self.assertIsNone(pause_choice(self.v,self.img,2,('辉煌岁月层级',2)))

    def test_missing_continue_must_read_exact_local_caption(self):
        rows={18:self.pause,27:self.pause[-1:],22:self.options[1:],81:[('维续',111,537)]}
        self.v.words.side_effect=lambda img,x,*_:rows.get(x,[])
        self.assertIsNone(pause_choice(self.v,self.img,2))
        rows[81]=[('继续',111,537)]
        self.assertEqual(pause_choice(self.v,self.img,2),(self.context,(127,597)))
        rows[22]=self.options[1:2]
        self.assertIsNone(pause_choice(self.v,self.img,2))

    def test_flickering_fraction_keeps_deadline_not_permission_to_escape(self):
        r=DoorRecovery()
        for t in range(20):
            self.assertIsNone(r.watch(3,True,t,approaching=True))
            self.assertIsNone(r.watch(None,True,t+.4))
        self.assertFalse(r.watch(3,True,20).action)
        self.assertIsNone(r.watch(None,True,20.3))
        self.assertFalse(r.watch(3,True,20.6).action)
        self.assertEqual(r.watch(3,True,21).action,'menu')
        self.assertIsNone(r.watch(None,True,23))
        self.assertIsNone(r.watch(3,True,23.5))

    def test_save_and_tier_lost_click_retry_only_while_same_page_persists(self):
        for key,point in [('save',(127,597)),('tier',(822,655))]:
            r=DoorRecovery()
            r.context=r.expected=self.context
            r.floor=2
            r.last=key,point
            r.record(1.)
            rows={18:self.pause,27:self.pause[-1:],22:self.options} if key=='save' else {
                20:[('希尔伯特旅馆',117,45)],682:[(self.context[0],822,655)]}
            self.v.words.side_effect=lambda img,x,*_:rows.get(x,[])
            for t in (4.1,7.8):
                self.assertFalse(r.observe(self.v,self.img,None,'',t).action)
                self.assertEqual(r.observe(self.v,self.img,None,'',t+.5).point,tuple(n*2 for n in point))
                self.assertTrue(r.still_valid(self.v,self.img))
                r.record(t+.5)
                self.assertEqual(r.deadline,121.)
            for t in (12,13,14):self.assertFalse(r.observe(self.v,self.img,None,'',t).action)

    def test_saved_room_mismatch_cancels_retry_and_wrong_return_is_rejected(self):
        r=DoorRecovery()
        r.floor=2
        r.context=self.context
        r.last='save',(127,597)
        r.record(1.)
        self.pause[2]=('3/12',61,148)
        self.assertFalse(r.observe(self.v,self.img,None,'',2).action)
        self.assertIsNone(r.menu_retry.point)
        r.phase='renew'
        self.v.words.side_effect=None
        self.v.words.return_value=[('辉煌岁月层级难度III',110,171)]
        with patch('hotel_resume.floor_number',return_value=2):
            for t in (4,5):self.assertFalse(r.observe(self.v,self.img,None,'doors',t).action)
        self.assertEqual(r.phase,'renew')

    def test_cursor_wait_page_change_revokes_pending_save_retry(self):
        r=DoorRecovery()
        r.floor=2
        r.context=r.expected=self.context
        r.last='save',(127,597)
        r.record(1.)
        for t in (4.1,4.6):s=r.observe(self.v,self.img,None,'',t)
        self.assertEqual(s.action,'click')
        self.options.pop(1)
        self.assertFalse(r.still_valid(self.v,self.img))
        self.assertIsNone(r.menu_retry.point)

    def test_pause_missing_fraction_retries_only_when_not_contradicted(self):
        self.v.words.side_effect=lambda img,x,*_: {18:self.pause[:2],29:self.pause[2:3],
                                                  27:self.pause[-1:]}.get(x,self.options)
        self.assertEqual(pause_choice(self.v,self.img,2)[0],self.context)
        self.assertIsNone(pause_choice(self.v,self.img,3))

    def test_distinguish_recovery_phase_timeouts(self):
        for phase,reason in [('pause','暂停页'),('save','原层级'),('tier','按钮'),('renew','返回原房间')]:
            r=DoorRecovery()
            r.phase=phase
            r.floor=7
            seen=r.observe(self.v,None,None,'',11)
            self.assertFalse(seen.action)
            self.assertTrue(r.halted)
            self.assertIn(reason,seen.label)
            self.assertIn('第 7 间',seen.label)

    def test_pause_thin_rank_and_missing_continue_retry_without_guessing(self):
        tier='窃语与秘辛层级'
        self.pause[2]=('7/12',60,148)
        self.pause[-1]=(tier+'难度',110,222)
        def read(img,x,y,right,bottom,threshold,scale):
            if x==18:return self.pause
            if x==27:return [(tier+'难度'+('I' if scale==3.5 else ''),116,222)]
            return self.options[1:] if scale==2 else self.options
        self.v.words.side_effect=read
        self.assertEqual(pause_choice(self.v,self.img,7),((tier,1),(127,597)))
        self.assertIsNone(pause_choice(self.v,self.img,6))
        self.v.words.side_effect=lambda img,x,*_: {18:self.pause,27:self.pause[-1:]}.get(x,self.options)
        self.assertIsNone(pause_choice(self.v,self.img,7))

    def test_slow_frames_do_not_renew_door_deadline_or_keep_pending_escape(self):
        h=Hotel()
        r=h.recovery
        r.watch(9,True,1,approaching=True)
        self.assertFalse(r.watch(9,True,31).action)
        h.interrupt(slow_frame=True)
        self.assertEqual(r.since,1)
        self.assertFalse(r.watch(9,True,33).action)
        self.assertEqual(r.watch(9,True,33.5).action,'menu')
        h.interrupt()
        self.assertIsNone(r.since)

    def test_visible_door_stuck_at_same_floor_also_saves_once(self):
        h=Hotel()
        with patch('hotel.room',return_value='doors'),patch('hotel.score',return_value=.96), \
                patch('hotel_route.floor_number',return_value=7),patch('hotel_route.doorway') as door:
            for n in range(41):
                door.return_value=('normal',410 if n//2%2 else 860,165)
                s=h.observe(self.img,None,self.v,self.cfg,n/2)
                self.assertNotEqual(s.action,'menu')
                if s.action:h.record(s,n/2)
            self.assertIn('过门超时',s.label)
            img2=self.img.copy()
            img2[200:260,300:360]=180
            s=h.observe(img2,None,self.v,self.cfg,20.4)
            self.assertEqual(s.action,'menu')
            h.record(s,20.5)
            self.assertEqual(h.recovery.used,{7})
            self.assertEqual(h.recovery.phase,'pause')

    def test_approach_has_own_deadline_but_reacquiring_cannot_extend_it(self):
        r=DoorRecovery()
        self.assertIsNone(r.watch(7,True,0))
        self.assertIsNone(r.watch(7,True,9,approaching=True))
        self.assertIsNone(r.watch(7,True,11))
        self.assertIsNone(r.watch(7,True,18,approaching=True))
        self.assertIsNone(r.watch(7,True,19))
        self.assertIsNone(r.watch(7,True,28.9,approaching=True))
        self.assertFalse(r.watch(7,True,29).action)
        self.assertEqual(r.watch(7,True,29.4,approaching=True).action,'menu')
        self.assertIsNone(r.watch(None,True,29.5,approaching=True))
        self.assertFalse(r.watch(7,True,30,approaching=True).action)
        self.assertEqual(r.watch(7,True,30.3,approaching=True).action,'menu')
        self.assertIsNone(r.watch(8,True,51,approaching=True))

    def test_recent_approach_earns_only_ten_seconds_and_resets_on_next_floor(self):
        r=DoorRecovery()
        self.assertIsNone(r.watch(4,True,0,approaching=True))
        self.assertIsNone(r.watch(4,True,16,approaching=True,progress=True))
        for t in (20,26,29.9):
            self.assertIsNone(r.watch(4,True,t,approaching=True,progress=t>20))
        self.assertTrue(r.extended)
        self.assertIn('过门超时',r.watch(4,True,30,progress=True).label)
        self.assertEqual(r.watch(4,True,30.4,progress=True).action,'menu')
        self.assertIsNone(r.watch(5,True,35))
        self.assertFalse(r.extended)
        self.assertIn('找门超时',r.watch(5,True,45,progress=True).label)

    def test_brief_objective_flicker_during_crossing_does_not_restart_timer(self):
        r=DoorRecovery()
        r.watch(6,True,0,approaching=True)
        r.watch(6,True,29.8)
        self.assertIsNone(r.watch(6,False,30))
        self.assertIn('过门超时',r.watch(6,True,30.4).label)
        self.assertIsNone(r.watch(6,False,30.6))
        self.assertFalse(r.watch(6,True,30.9).action)
        self.assertEqual(r.watch(6,True,31.3).action,'menu')

    def test_stale_progress_and_late_detections_do_not_cancel_recovery(self):
        r=DoorRecovery()
        r.watch(4,True,0,approaching=True)
        r.watch(4,True,24,progress=True)
        self.assertIn('过门超时',r.watch(4,True,30).label)
        self.assertEqual(r.watch(4,True,30.3,progress=True).action,'menu')

    def test_restore_from_verified_floor_via_lobby_and_same_tier(self):
        h=Hotel()
        r=h.recovery
        rows={24:[self.pause[-1]],18:self.pause,27:[('辉煌岁月层级难度',110,222)],22:self.options}
        self.v.words.side_effect=lambda img,x,*_:rows.get(x,[])
        for t in (0,30,30.3):
            s=r.watch(2,True,t,approaching=True,reader=self.v,img=self.img)
        self.assertEqual((s.action,r.expected),('menu',self.context))
        h.record(s,30.3)
        self.assertIsNone(pause_choice(self.v,self.img,2))
        self.assertIsNone(pause_choice(self.v,self.img,2,('窃语与秘辛层级',1)))
        rows[27]=[('辉煌岁月层级难度II',110,222)]
        self.assertIsNone(pause_choice(self.v,self.img,2,r.expected))
        rows[27]=[('辉煌岁月层级难度',110,222)]
        for t in (31,31.2):s=h.observe(self.img,None,self.v,self.cfg,t)
        self.assertEqual(s.point,(254,1194))
        self.assertTrue(r.still_valid(self.v,self.img))
        h.record(s,31.2)
        rows.clear()
        rows.update({20:[('希尔伯特旅馆',117,45)],682:[('辉煌岁月层级',822,655),('窃语与秘辛层级',1024,604)]})
        for t in (33,33.2):s=h.observe(self.img,None,self.v,self.cfg,t)
        self.assertEqual(s.point,(1644,1310))
        h.record(s,33.2)
        rows[705]=[('终止并结算',802,650),('续订客房',1120,651)]
        with patch('hotel_resume.level_info',return_value=self.context):
            for t in (35,35.2):s=h.observe(self.img,None,self.v,self.cfg,t)
            self.assertEqual(s.point,(2240,1302))
            h.record(s,35.2)
        with patch('hotel.room',return_value='lobby'),patch('hotel.door_objective',return_value=True):
            rows[19]=[('3/12',55,111)]
            for t in (37,37.2):self.assertFalse(h.observe(self.img,None,self.v,self.cfg,t).action)
            self.assertEqual(r.phase,'renew')
            rows[19]=[('2/12',55,111)]
            for t in (38,38.2):self.assertFalse(h.observe(self.img,None,self.v,self.cfg,t).action)
        self.assertFalse(r.phase)
        self.assertEqual(r.used,{2})

    def test_two_verified_frames_and_preserved_budget(self):
        h=Hotel()
        h.chest.spent=60
        with patch('hotel.room',return_value='doors'),patch('hotel.score',return_value=.96), \
                patch('hotel_route.floor_number',return_value=2),patch('hotel_route.doorway',return_value=None):
            for i in range(21):
                s=h.observe(self.img,None,self.v,self.cfg,i/2)
                self.assertNotEqual(s.action,'menu')
            s=h.observe(self.img,None,self.v,self.cfg,10.4)
            self.assertEqual(s.action,'menu')
            h.record(s,10.5)
        self.assertFalse(h.observe(self.img,None,self.v,self.cfg,11.1).action)
        s=h.observe(self.img,None,self.v,self.cfg,11.4)
        self.assertEqual((s.action,s.point),('click',(254,1194)))
        self.assertTrue(h.recovery.still_valid(self.v,self.img))
        self.options[1]=('退出战斗',127,597)
        self.assertFalse(h.recovery.still_valid(self.v,self.img))
        h.record(s,11.5)
        self.options[:]=[('终止并结算',802,650),('续订客房',1120,651)]
        with patch('hotel_resume.level_info',return_value=self.context):
            self.assertFalse(h.observe(self.img,None,self.v,self.cfg,13.).action)
            s=h.observe(self.img,None,self.v,self.cfg,13.3)
            self.assertEqual(s.point,(2240,1302))
            self.assertTrue(h.recovery.still_valid(self.v,self.img))
            h.record(s,13.4)
        with patch('hotel.room',return_value='doors'),patch('hotel_resume.floor_number',return_value=2):
            for t in (15.,15.3):self.assertFalse(h.observe(self.img,None,self.v,self.cfg,t).action)
        self.assertFalse(h.recovery.phase)
        self.assertEqual(h.chest.spent,60)
        h.recovery.watch(2,True,16)
        self.assertFalse(h.recovery.watch(2,True,27).action)
        self.assertTrue(h.recovery.halted)

    def test_second_reset_only_after_a_verified_crossing_and_never_a_third(self):
        r=DoorRecovery()
        for attempt,start in enumerate((0,60),1):
            r.watch(3,True,start,approaching=True)
            if attempt==2:r.watch(3,True,start+2,approaching=True,progress=True)
            self.assertFalse(r.watch(3,True,start+20).action)
            self.assertEqual(r.watch(3,True,start+21).action,'menu')
            self.assertFalse(r.repeated)
            r.record(start+31)
            r.phase=''
            r.interrupt()
        self.assertEqual(r.repeated,{3})
        r.watch(3,True,120,approaching=True)
        self.assertFalse(r.watch(3,True,151).action)
        self.assertTrue(r.halted)

    def test_recovery_renew_retries_same_stay_twice_without_extending_deadline(self):
        r=DoorRecovery()
        r.context=self.context
        r.floor=2
        r.last=('renew',(1120,651))
        r.record(1.)
        self.options[:]=[('终止并结算',802,650),('续订客房',1120,651)]
        with patch('hotel_resume.level_info',return_value=self.context):
            for t in (4.1,7.8):
                self.assertFalse(r.observe(self.v,self.img,None,'',t).action)
                self.assertEqual(r.observe(self.v,self.img,None,'',t+.5).point,(2240,1302))
                self.assertTrue(r.still_valid(self.v,self.img))
                r.record(t+.5)
                self.assertEqual(r.deadline,121.)
            for t in (12,13,14):self.assertFalse(r.observe(self.v,self.img,None,'',t).action)
            self.assertEqual(r.retry.presses,3)

    def test_recovery_renew_cannot_click_registration_after_loading(self):
        r=DoorRecovery()
        r.context=self.context
        r.last=('renew',(1120,651))
        r.record(1.)
        with patch('hotel_resume.level_info',return_value=self.context):
            self.options[:]=[('登记入住',1120,651)]
            self.assertFalse(r.observe(self.v,self.img,None,'',1.5).action)
            self.options[:]=[('续订客房',1120,651)]
            for t in (5.,6.,7.):self.assertFalse(r.observe(self.v,self.img,None,'',t).action)

    def test_resumed_fight_restarts_at_hourglass(self):
        h=Hotel()
        r=h.recovery
        r.floor=2
        r.phase='renew'
        r.deadline=60
        self.options[:]=[('开启战斗',80,204)]
        with patch('hotel.room',return_value='lobby'),patch('hotel_resume.floor_number',return_value=2), \
                patch('hotel.find_glass',return_value=(570,344,112)):
            for now in (33,33.3):
                self.assertFalse(h.observe(self.img,None,self.v,self.cfg,now).action)
            self.assertFalse(r.phase)
            self.assertFalse(h.observe(self.img,None,self.v,self.cfg,34).action)
            self.assertEqual(h.observe(self.img,None,self.v,self.cfg,34.3).action,'near')
            with patch('hotel.score',side_effect=lambda g,k: .95 if k in ('start','key') else 0):
                self.assertFalse(h.observe(self.img,None,self.v,self.cfg,34.6).action)
                self.assertEqual(h.observe(self.img,None,self.v,self.cfg,34.9).action,'F')

    def test_recovery_restore_uses_last_idle_location_and_respects_user(self):
        import actions
        old,goal=(121,512),(254,1192)
        with patch('actions.w') as w,patch('actions.win32api.SetCursorPos') as move, \
                patch('actions.down',return_value=False),patch('actions.time.sleep'):
            w.ClientToScreen.return_value=goal
            for taken in (False,True):
                move.reset_mock()
                w.GetCursorPos.side_effect=[old,old,old,goal,(999,777) if taken else goal,old]
                attempt=actions.InputAttempt()
                self.assertTrue(actions.cursor_message(10,*goal,0,lambda:True,lambda:True,
                                                       lambda:True,True,attempt))
                self.assertEqual(attempt.cursor_restored,not taken)
                self.assertEqual([c.args[0] for c in move.call_args_list],[goal] if taken else [goal,old])

    def test_cancel_on_marker_or_floor_change(self):
        r=DoorRecovery()
        for now in (0,5,10):r.watch(2,True,now)
        self.assertIsNone(r.watch(2,False,11))
        self.assertIsNone(r.watch(2,True,12))
        self.assertIsNone(r.watch(3,True,24))
        r.interrupt()
        self.assertIsNone(r.watch(3,True,37))

    def test_never_settle_or_restart(self):
        self.assertIsNone(pause_choice(self.v,self.img,1))
        self.options.append(('保留进度',128,598))
        self.assertIsNone(pause_choice(self.v,self.img,2))
        self.options[:]=[('终止并结算',968,650),('登记入住',1120,651)]
        with patch('hotel_resume.level_info',return_value=self.context):
            self.assertIsNone(renew(self.v,self.img,self.context))
            self.options[1]=('续订客房',1120,651)
            self.assertIsNone(renew(self.v,self.img,('辉煌岁月层级',3)))
            self.assertEqual(renew(self.v,self.img,self.context),(1120,651))

    def test_confirmed_pause_allows_cursor_wait_but_still_times_out(self):
        r=DoorRecovery()
        r.floor=2
        r.last=('pause',2)
        r.record(1.)
        self.assertFalse(r.observe(self.v,self.img,None,'',2.).action)
        self.assertEqual(r.observe(self.v,self.img,None,'',13.).action,'click')
        self.assertIn('未能完成点击',r.observe(self.v,self.img,None,'',21.).label)
        self.assertTrue(r.halted)

    def test_pause_menu_without_recovery_and_active_combat_do_not_save(self):
        h=Hotel()
        with patch('hotel.room',return_value=''),patch.object(h.entry,'observe',return_value=None):
            for t in (0,1,2):
                self.assertFalse(h.observe(self.img,None,self.v,self.cfg,t).action)
        h.recovery.phase='pause'
        self.assertFalse(h.observe(self.img,('战斗中',(),''),self.v,self.cfg,3).action)
        self.assertTrue(h.recovery.halted)

    def test_expired_recovery_skips_slow_route_ocr_to_send_escape(self):
        h=Hotel()
        h.recovery.watch(5,True,1.,approaching=True)
        h.last_frame=31.
        h.stage='doors'
        self.v.words.side_effect=None
        self.v.words.return_value=[('辉煌岁月层级难度川',110,171)]
        self.img[166:176,[163,167,168,172,173]]=220
        with patch('hotel.room',return_value='doors'),patch('hotel.score',return_value=.96), \
                patch('hotel.floor_number',return_value=5), \
                patch.object(h.route,'observe',side_effect=AssertionError('route.observe should be skipped')):
            s1=h.observe(self.img,None,self.v,self.cfg,31.5)
            self.assertFalse(s1.action)
            self.assertIn('过门超时',s1.label)
            s2=h.observe(self.img,None,self.v,self.cfg,32.0)
            self.assertEqual(s2.action,'menu')
            self.assertEqual(h.recovery.expected,('辉煌岁月层级',3))

    def test_expired_recovery_reuses_header_ocr_without_extra_floor_or_context_calls(self):
        h=Hotel()
        h.recovery.watch(5,True,1.,approaching=True)
        h.last_frame=31.
        h.stage='doors'
        rows={
            (20,89,235,226):[('5/12',55,111),('辉煌岁月层级难度川',105,171),('选择一扇门进入下一房间',125,203)],
            (20,20,245,70):[('Esc',42,45)],
            (33,185,216,222):[('选择一扇门进入下一房间',125,203)],
        }
        calls=[]
        def read(img,x,y,r,b,*args):
            calls.append((x,y,r,b))
            return rows.get((x,y,r,b),[])
        self.v.words.side_effect=read
        self.img[20:40,20:40]=220
        self.img[166:176,[163,167,168,172,173]]=220
        scores={'exit':.66,'progress':.64,'level':.68,'doors':.58}
        with patch('hotel.room',return_value=''),patch('hotel.score',side_effect=lambda g,k:scores.get(k,0)), \
                patch('hotel.timed_battle',return_value=''), \
                patch.object(h.route,'observe',side_effect=AssertionError('route.observe should be skipped')):
            s1=h.observe(self.img,None,self.v,self.cfg,31.5)
            self.assertFalse(s1.action)
            self.assertNotIn((19,95,106,128),calls)
            self.assertNotIn((24,156,262,184),calls)
            img2=self.img.copy()
            img2[200:260,300:360]=180
            s2=h.observe(img2,None,self.v,self.cfg,32.0)
            self.assertEqual(s2.action,'menu')
            self.assertEqual(h.recovery.expected,('辉煌岁月层级',3))
