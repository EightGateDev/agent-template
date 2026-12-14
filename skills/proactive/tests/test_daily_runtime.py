import json
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import daily_runtime as d


def test_daily_opportunities_and_quiet_hours():
    assert d.gate(datetime(2026,9,8,12,tzinfo=timezone.utc),{},0,None)=='due'
    assert d.gate(datetime(2026,9,8,23,tzinfo=timezone.utc),{},0,None)=='quiet'
    assert d.gate(datetime(2026,9,8,12,tzinfo=timezone.utc),{'enabled':False},0,None)=='paused'
    assert d.gate(datetime(2026,9,8,17,tzinfo=timezone.utc),{},1,60)=='gap'
    assert d.gate(datetime(2026,9,8,18,tzinfo=timezone.utc),{},1,300)=='due'


def test_no_reply_does_not_disable_next_day():
    assert d.gate(datetime(2026,9,9,12,tzinfo=timezone.utc),{},0,None)=='due'


def test_overnight_awake_window():
    p={'awake_start':18,'awake_end':3,'first_contact':20}
    assert d.gate(datetime(2026,9,8,23,tzinfo=timezone.utc),p,0,None)=='due'
    assert d.gate(datetime(2026,9,9,1,tzinfo=timezone.utc),p,0,None)=='due'
    assert d.gate(datetime(2026,9,9,5,tzinfo=timezone.utc),p,0,None)=='quiet'


def test_receipt_not_log_closes_day(tmp_path):
    store=d.Store(tmp_path)
    assert store.count('2026-09-08')==0
    row=store.create('2026-09-08','42','topic',100)
    store.update(row,status='draft',text='Новий привід')
    assert store.count('2026-09-08')==0
    store.update(row,status='delivered',message_id=25,delivered_at=110)
    assert store.count('2026-09-08')==1


def test_cached_draft_retried_without_model(tmp_path):
    store=d.Store(tmp_path);rid=store.create('2026-09-08','42','topic',100)
    store.update(rid,status='draft',text='Корисний результат')
    assert not d.deliver(store,rid,lambda c,t:(False,None,30),100)
    assert store.get(rid)['status']=='draft'
    assert d.deliver(store,rid,lambda c,t:(True,55,0),161)
    assert store.get(rid)['message_id']==55


def test_unknown_delivery_is_not_replayed(tmp_path):
    store=d.Store(tmp_path);rid=store.create('2026-09-08','42','topic',100)
    store.update(rid,status='draft',text='test')
    d.deliver(store,rid,lambda c,t:(None,None,0),100)
    assert store.get(rid)['status']=='uncertain'
    assert not d.deliver(store,rid,lambda *a:(_ for _ in ()).throw(AssertionError('duplicate')),200)


def test_topic_cooldown_and_rotation(tmp_path):
    store=d.Store(tmp_path);rid=store.create('2026-09-08','42','a',100)
    store.update(rid,status='delivered',message_id=1,delivered_at=100)
    candidates=[{'id':'a','source':'open_loops','text':'old'},{'id':'b','source':'goals','text':'new'}]
    assert [x['id'] for x in d.fresh_topics(candidates,store,200)]==['b']


def test_invalid_or_invented_topic_rejected():
    import pytest
    with pytest.raises(ValueError):d.validate({'text':'Hello','topic_id':'invented','action':'send'},['a'])
    with pytest.raises(ValueError):d.validate({'text':'x'*1400,'topic_id':'a','action':'send'},['a'])


def test_claude_and_codex_do_not_resume_main_chat(tmp_path):
    for harness in ['claude','codex']:
        cmd=d.command(harness,tmp_path,'draft only')
        assert not any(x in cmd for x in ['--resume','--continue'])
    assert '--no-session-persistence' in d.command('claude',tmp_path,'x')
    assert '--ephemeral' in d.command('codex',tmp_path,'x')


def setup_run(monkeypatch):
    import topics
    monkeypatch.setattr(topics,'collect',lambda *a:[])
    monkeypatch.setattr(topics,'from_open_loops',lambda *a,**kw:[])
    monkeypatch.setattr(d,'history',lambda *a:[])
    calls=[]
    def draft(env,root,owner,harness,candidates,store,now):
        calls.append('draft')
        return {'action':'send','topic_id':candidates[0]['id'],'text':'Думка до нашої розмови','reason':'continuity'}
    monkeypatch.setattr(d,'generate',draft)
    monkeypatch.setattr(d,'send',lambda *a:(calls.append('send') or True,123,0))
    return calls


def test_end_to_end_receipt_no_reply_and_next_day(tmp_path,monkeypatch):
    calls=setup_run(monkeypatch);env={'TELEGRAM_OWNER_ID':'42'}
    noon=datetime(2026,8,8,12,tzinfo=timezone.utc)
    assert d.run(tmp_path,env,noon)=='delivered'
    assert json.loads((tmp_path/'proactive/last_contact.json').read_text())['message_id']==123
    assert d.run(tmp_path,env,noon.replace(hour=18))=='daily-covered-no-reply'
    assert d.run(tmp_path,env,noon.replace(day=9))=='delivered'
    assert calls==['draft','send','draft','send']


def test_failed_delivery_reuses_draft_without_new_model(tmp_path,monkeypatch):
    calls=setup_run(monkeypatch);env={'TELEGRAM_OWNER_ID':'42'}
    noon=datetime(2026,8,8,12,tzinfo=timezone.utc)
    monkeypatch.setattr(d,'send',lambda *a:(False,None,60))
    assert d.run(tmp_path,env,noon)=='delivery-pending'
    monkeypatch.setattr(d,'send',lambda *a:(True,234,0))
    assert d.run(tmp_path,env,noon.replace(minute=2))=='delivered'
    assert calls==['draft']


def test_evening_attempt_reserved_after_day_failures(tmp_path,monkeypatch):
    setup_run(monkeypatch);env={'TELEGRAM_OWNER_ID':'42'}
    noon=datetime(2026,8,8,12,tzinfo=timezone.utc)
    def fail(*a):raise RuntimeError('temporarily unavailable')
    monkeypatch.setattr(d,'generate',fail)
    for hour in [12,13,14]:assert d.run(tmp_path,env,noon.replace(hour=hour))=='draft-failed'
    assert d.run(tmp_path,env,noon.replace(hour=15))=='draft-budget'
    assert d.run(tmp_path,env,noon.replace(hour=20))=='draft-failed'


def test_owner_speaking_during_draft_prevents_stale_send(tmp_path,monkeypatch):
    calls=setup_run(monkeypatch);env={'TELEGRAM_OWNER_ID':'42'}
    reads=iter([[],[{'direction':'in','text':'Зачекай','ts':'2026-08-08T12:00:30Z'}]])
    monkeypatch.setattr(d,'history',lambda *a:next(reads))
    assert d.run(tmp_path,env,datetime(2026,8,8,12,tzinfo=timezone.utc))=='owner-spoke'
    assert calls==['draft']


def test_model_cannot_use_its_own_stop_as_owner_preference(tmp_path,monkeypatch):
    import pytest
    class Process:
        returncode=0
        def communicate(self,**kw):
            return json.dumps({'structured_output':{'action':'skip','topic_id':'','text':'не пиши сьогодні','reason':'user_preference'}}),''
    monkeypatch.setattr(d.subprocess,'Popen',lambda *a,**kw:Process())
    monkeypatch.setattr(d,'history',lambda *a:[{'direction':'out','text':'не пиши сьогодні'}])
    args=({},tmp_path,'42','claude',[],d.Store(tmp_path),datetime(2026,8,8,tzinfo=timezone.utc))
    with pytest.raises(ValueError,match='quoted owner request'):d.generate(*args)
    monkeypatch.setattr(d,'history',lambda *a:[{'direction':'in','text':'Будь ласка, не пиши сьогодні'}])
    assert d.generate(*args)['action']=='skip'


def test_operator_retry_keeps_quiet_hours_and_daily_budget(tmp_path,monkeypatch):
    calls=setup_run(monkeypatch);env={'TELEGRAM_OWNER_ID':'42'}
    noon=datetime(2026,8,8,12,tzinfo=timezone.utc)
    store=d.Store(tmp_path);rid=store.create('2026-08-08','42','topic',noon.timestamp()-30)
    store.update(rid,status='failed')
    assert d.run(tmp_path,env,noon)=='draft-backoff'
    assert d.run(tmp_path,env,noon,retry_now=True)=='delivered'
    assert d.run(tmp_path,env,noon.replace(hour=23),retry_now=True)=='quiet'
    assert calls==['draft','send']


# ── One nudge after silence instead of the clock ──────────

def _chat(*rows):
    return [{'direction':a,'text':b,'ts':c} for a,b,c in rows]


def silence_env():
    return {'TELEGRAM_OWNER_ID':'42','PROACTIVE_SILENCE_NUDGE_HOURS':'6'}


TALKED=_chat(('in','/start','2026-11-03T08:00:00+00:00'),
             ('in','Привіт, я Макс, веду таргет','2026-11-03T09:00:00+00:00'),
             ('out','Що зараз забирає найбільше часу?','2026-11-03T09:01:00+00:00'))


def test_silence_knob_is_dormant_unless_set():
    for value in ['', 'шість', '0', '-1']:
        assert d.silence_hours({'PROACTIVE_SILENCE_NUDGE_HOURS':value}) is None
    assert d.silence_hours({}) is None
    assert d.silence_hours({'PROACTIVE_SILENCE_NUDGE_HOURS':'6'})==6


def test_after_a_real_conversation_the_nudge_waits_six_hours():
    at=lambda h,m=0:datetime(2026,11,3,h,m,tzinfo=timezone.utc)
    assert d.silence_contact(TALKED,[],at(15),6)==('wait','retention')
    assert d.silence_contact(TALKED,[],at(15,2),6)==('nudge','retention')


def test_owner_who_only_pressed_start_keeps_the_two_hour_intro_nudge():
    chat=_chat(('in','/start','2026-11-03T08:00:00+00:00'),
               ('out','Привіт! Як до тебе звертатися?','2026-11-03T08:01:00+00:00'))
    assert d.silence_contact(chat,[],datetime(2026,11,3,10,tzinfo=timezone.utc),6)==('wait','intro')
    assert d.silence_contact(chat,[],datetime(2026,11,3,10,2,tzinfo=timezone.utc),6)==('nudge','intro')


def test_a_voice_message_counts_as_the_owner_speaking():
    chat=_chat(('in','/start','2026-11-03T08:00:00+00:00'),
               ('in','(voice message)','2026-11-03T08:05:00+00:00'),
               ('out','Почула тебе!','2026-11-03T08:06:00+00:00'))
    assert d.silence_contact(chat,[],datetime(2026,11,3,11,tzinfo=timezone.utc),6)==('wait','retention')


def test_one_nudge_per_silence_until_the_owner_writes_again():
    nudged=[{'delivered_at':datetime(2026,11,3,15,5,tzinfo=timezone.utc).timestamp()}]
    late=datetime(2026,11,5,15,tzinfo=timezone.utc)
    assert d.silence_contact(TALKED,nudged,late,6)==('already-nudged',None)
    chat=TALKED+_chat(('in','Я тут, був у дорозі','2026-11-04T08:00:00+00:00'),
                      ('out','Тоді почнемо з пошти?','2026-11-04T08:01:00+00:00'))
    assert d.silence_contact(chat,nudged,late,6)==('nudge','retention')


def test_unanswered_owner_message_is_reply_debt_not_silence():
    chat=TALKED+_chat(('in','Допоможи з поштою','2026-11-03T09:05:00+00:00'))
    later=datetime(2026,11,3,20,tzinfo=timezone.utc)
    assert d.silence_contact(chat,[],later,6)==('owner-waiting',None)
    assert d.silence_contact([],[],later,6)==('not-started',None)


def test_silence_replaces_the_clock_contact(tmp_path,monkeypatch):
    """The 12:00/17:00 clock drafted mid-conversation: 17 refused drafts in a day."""
    calls=setup_run(monkeypatch)
    monkeypatch.setattr(d,'history',lambda *a:TALKED)
    chosen=[]
    def draft(env,root,owner,harness,candidates,store,now):
        calls.append('draft');chosen.extend(candidates)
        return {'action':'send','topic_id':candidates[0]['id'],'text':'Максе, підкинути ідею на ранок?','reason':'silence'}
    monkeypatch.setattr(d,'generate',draft)
    noon=datetime(2026,11,3,12,tzinfo=timezone.utc)
    assert d.run(tmp_path,silence_env(),noon)=='silence-wait'
    assert calls==[]
    assert d.run(tmp_path,silence_env(),noon.replace(hour=15,minute=2))=='delivered'
    assert [(c['source'],c['ref'].split('-')[0]) for c in chosen]==[('silence','retention')]
    assert d.run(tmp_path,silence_env(),noon.replace(hour=20))=='silence-already-nudged'
    assert d.run(tmp_path,silence_env(),noon.replace(day=4))=='silence-already-nudged'
    assert calls==['draft','send']


def test_silence_nudge_never_goes_out_at_night(tmp_path,monkeypatch):
    calls=setup_run(monkeypatch)
    chat=_chat(('in','/start','2026-11-03T15:00:00+00:00'),('in','Привіт','2026-11-03T15:05:00+00:00'),
               ('out','Як до тебе звертатися?','2026-11-03T15:06:00+00:00'))
    monkeypatch.setattr(d,'history',lambda *a:chat)
    assert d.run(tmp_path,silence_env(),datetime(2026,11,3,23,tzinfo=timezone.utc))=='quiet'
    assert d.run(tmp_path,silence_env(),datetime(2026,11,4,10,30,tzinfo=timezone.utc))=='not-yet'
    assert d.run(tmp_path,silence_env(),datetime(2026,11,4,12,tzinfo=timezone.utc))=='delivered'
    assert calls==['draft','send']


def test_dry_run_reports_the_decision_without_drafting(tmp_path,monkeypatch):
    calls=setup_run(monkeypatch)
    monkeypatch.setattr(d,'history',lambda *a:TALKED)
    at=datetime(2026,11,3,16,tzinfo=timezone.utc)
    assert d.run(tmp_path,silence_env(),at,dry_run=True)=='would-nudge-retention'
    assert d.run(tmp_path,{'TELEGRAM_OWNER_ID':'42'},at,dry_run=True)=='would-draft'
    assert calls==[]
    assert d.Store(tmp_path).db.execute('SELECT count(*) FROM contacts').fetchone()[0]==0


def test_contract_has_no_canned_closing_left_to_copy():
    """Nudges used to end with the contract's own sample question, verbatim."""
    text=(Path(d.__file__).with_name('DAILY.md')).read_text(encoding='utf8')
    assert 'простий вибір «продовжимо' not in text
    assert '## Нагадування після тиші' in text


def test_preview_drafts_the_nudge_without_storing_or_sending(tmp_path,monkeypatch):
    monkeypatch.setattr(d,'history',lambda *a:TALKED)
    monkeypatch.setattr(d,'send',lambda *a:(_ for _ in ()).throw(AssertionError('preview must not send')))
    seen=[]
    def draft(env,root,owner,harness,candidates,store,now):
        seen.extend(candidates)
        return {'action':'send','topic_id':candidates[0]['id'],'text':'Максе, тук-тук 🙈','reason':'tone'}
    monkeypatch.setattr(d,'generate',draft)
    assert d.preview(tmp_path,silence_env())=='[retention] Максе, тук-тук 🙈'
    assert seen[0]['source']=='silence'
    assert d.Store(tmp_path).db.execute('SELECT count(*) FROM contacts').fetchone()[0]==0
    monkeypatch.setattr(d,'history',lambda *a:TALKED+_chat(('in','Ти тут?','2026-11-03T09:05:00+00:00')))
    assert d.preview(tmp_path,silence_env())=='no-preview: owner-waiting'


def test_preview_skips_an_owner_already_nudged_in_this_pause(tmp_path,monkeypatch):
    monkeypatch.setattr(d,'history',lambda *a:TALKED)
    monkeypatch.setattr(d,'generate',lambda *a:(_ for _ in ()).throw(AssertionError('no draft')))
    store=d.Store(tmp_path);rid=store.create('2026-11-03','42','t',0)
    store.update(rid,status='delivered',message_id=7,delivered_at=datetime(2026,11,3,15,5,tzinfo=timezone.utc).timestamp())
    assert d.preview(tmp_path,silence_env())=='no-preview: already-nudged'
