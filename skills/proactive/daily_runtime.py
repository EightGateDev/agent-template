#!/usr/bin/env python3
"""Daily contact: shared policy and receipts, native isolated drafting per harness.

Only this worker sends proactive drafts. A model's 'wrote' log is never a receipt.
Other profiles continue through pulse_worker unchanged.
"""
from __future__ import annotations
import hashlib
import json
import os
import sqlite3
import subprocess
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

SCHEMA = {'type':'object','properties':{
    'action':{'type':'string','enum':['send','skip']},
    'topic_id':{'type':'string'},'text':{'type':'string'},'reason':{'type':'string'}},
    'required':['action','topic_id','text','reason'],'additionalProperties':False}


def gate(local, prefs, count, minutes_since):
    if prefs.get('enabled') is False:
        return 'paused'
    until=prefs.get('pause_until')
    if until and datetime.fromisoformat(until.replace('Z','+00:00')) > local:
        return 'paused'
    start=float(prefs.get('awake_start',10));end=float(prefs.get('awake_end',22))
    hour=local.hour+local.minute/60
    awake=(start<=hour<end) if start<end else (hour>=start or hour<end)
    if not awake:return 'quiet'
    if count>=int(prefs.get('max_daily',2)):return 'covered'
    if minutes_since is not None and minutes_since<float(prefs.get('min_gap_minutes',240)):
        return 'gap'
    first=float(prefs.get('first_contact',12))
    # Compare elapsed time within the awake window; works for night-shift owners too.
    if count==0 and (hour-start)%24 < (first-start)%24:return 'not-yet'
    if count>0 and (hour-start)%24 < (float(prefs.get('extra_contact',17))-start)%24:return 'not-yet'
    return 'due'


class Store:
    def __init__(self,root):
        self.root=Path(root);folder=self.root/'proactive';folder.mkdir(parents=True,exist_ok=True)
        self.db=sqlite3.connect(folder/'contact.sqlite3')
        self.db.row_factory=sqlite3.Row
        self.db.executescript('''PRAGMA journal_mode=WAL; PRAGMA synchronous=FULL;
        CREATE TABLE IF NOT EXISTS contacts(id INTEGER PRIMARY KEY,day TEXT,chat TEXT,topic TEXT,
          created REAL,status TEXT DEFAULT 'generating',text TEXT DEFAULT '',message_id INTEGER,
          delivered_at REAL,retry_at REAL DEFAULT 0,reason TEXT DEFAULT '');''')
    def create(self,day,chat,topic,now):
        with self.db:
            return self.db.execute('INSERT INTO contacts(day,chat,topic,created) VALUES (?,?,?,?)',(day,chat,topic,now)).lastrowid
    def update(self,rid,**fields):
        allowed={'status','text','message_id','delivered_at','retry_at','reason','topic'}
        assert fields.keys()<=allowed
        with self.db:self.db.execute('UPDATE contacts SET '+','.join(k+'=?' for k in fields)+' WHERE id=?',(*fields.values(),rid))
    def get(self,rid):return dict(self.db.execute('SELECT * FROM contacts WHERE id=?',(rid,)).fetchone())
    def count(self,day):return self.db.execute("SELECT count(*) FROM contacts WHERE day=? AND status='delivered'",(day,)).fetchone()[0]
    def recent(self):return [dict(r) for r in self.db.execute("SELECT * FROM contacts WHERE status='delivered' ORDER BY id DESC LIMIT 10")]


def deliver(store,rid,sender,now):
    row=store.get(rid)
    if row['status']!='draft' or row['retry_at']>now:return False
    # A crash after this point is ambiguous: never blindly re-send it on restart.
    store.update(rid,status='sending')
    ok,mid,delay=sender(row['chat'],row['text'])
    if ok and mid:
        store.update(rid,status='delivered',message_id=mid,delivered_at=now)
        return True
    store.update(rid,status='uncertain' if ok is None else 'draft',retry_at=now+max(60,delay))
    return False


def send(env,chat,text):
    token=env.get('TELEGRAM_BOT_TOKEN','')
    if not token:return False,None,900
    req=urllib.request.Request('https://api.telegram.org/bot'+token+'/sendMessage',
        data=json.dumps({'chat_id':chat,'text':text}).encode(),headers={'Content-Type':'application/json'})
    try:
        with urllib.request.urlopen(req,timeout=20) as response:result=json.load(response)
        return bool(result.get('ok')), (result.get('result') or {}).get('message_id'),60
    except urllib.error.HTTPError as exc:
        try:body=json.loads(exc.read())
        except ValueError:body={}
        return False,None,max(60,int((body.get('parameters') or {}).get('retry_after',900)))
    except (OSError,ValueError):return None,None,0


def fresh_topics(candidates,store,now):
    used={r['topic'] for r in store.recent() if now-r['delivered_at']<72*3600}
    return [c for c in candidates if c['id'] not in used]


INTRO_NUDGE_HOURS=2


def silence_hours(env):
    """Owner silence (hours) that earns one nudge, from PROACTIVE_SILENCE_NUDGE_HOURS.

    Unset or invalid keeps the clock-driven daily contact exactly as it was.
    """
    try:hours=float(str(env.get('PROACTIVE_SILENCE_NUDGE_HOURS') or '').strip())
    except ValueError:return None
    return hours if hours>0 else None


def silence_contact(chat, recent, now, hours):
    """One nudge per silence: after 2h while the owner has sent only /start, then after `hours`.

    Silence runs from the agent's last word. An unanswered owner message is reply debt, not
    silence, and any initiative after the owner's last message closes the episode until they
    write again: one nudge per pause, no spam.
    """
    dated=[]
    for message in chat:
        try: ts=datetime.fromisoformat(str(message['ts']).replace('Z','+00:00')).timestamp()
        except (KeyError,TypeError,ValueError): continue
        dated.append((ts,message.get('direction'),str(message.get('text') or '').strip()))
    inbound=[(ts,text) for ts,direction,text in dated if direction=='in']
    if not inbound:return 'not-started',None
    last_in=max(ts for ts,_ in inbound)
    outbound=[ts for ts,direction,_ in dated if direction=='out' and ts>=last_in]
    if not outbound:return 'owner-waiting',None
    if any(float(row.get('delivered_at') or 0)>last_in for row in recent):return 'already-nudged',None
    phase='retention' if any(not text.startswith('/start') for _,text in inbound) else 'intro'
    if now.timestamp()-max(outbound)<(hours if phase=='retention' else INTRO_NUDGE_HOURS)*3600:
        return 'wait',phase
    return 'nudge',phase


def silence_candidate(chat, phase, hours, n=None):
    last_out=next((m.get('text','') for m in reversed(chat) if m.get('direction')=='out'),'')
    # One id per nudge: fresh_topics() would otherwise hide the next one for 72h. The old one-per-silence
    # contract (n is None) keeps one id per silence episode.
    episode=next((str(m.get('ts')) for m in reversed(chat) if m.get('direction')=='in'),'')
    if phase=='intro':
        text='Людина натиснула /start і поки нічого не написала. Одне тепле нагадування про знайомство.'
    else:
        text=(f'Людина мовчить понад {hours:g} год після вашої розмови. Оживи відкриту нитку або '
              'запропонуй одну конкретну регулярну справу й спитай, що ще налаштуємо.')
    if n:
        text+=f' Це вже {n+1}-е нагадування за цю тишу: коротше, легше й на іншу тему, ніж попередні.'
    ref=phase+'-'+episode+('' if n is None else '-'+str(n))
    return {'source':'silence','ref':ref,
            'text':text+' Останнє повідомлення агента: '+last_out[:300]}


def contract_text(env=None):
    return Path(__file__).with_name('DAILY.md').read_text(encoding='utf8')


def _dated(chat):
    out=[]
    for message in chat:
        try: ts=datetime.fromisoformat(str(message['ts']).replace('Z','+00:00')).timestamp()
        except (KeyError,TypeError,ValueError): continue
        out.append((ts,message.get('direction'),str(message.get('text') or '').strip()))
    return out


def history(root,owner,harness,codex_home=None):
    """Actual owner thread, not a guess that silence implies an unfinished task."""
    if harness=='codex':
        try:
            home=Path(codex_home) if codex_home else root
            state=json.loads((home/'.config/Incursa/CodexTelegram/telegram-state.json').read_text())
            sid=state['ActiveSessionsByUserId'][owner]
            files=sorted((home/'.codex/sessions').glob('**/*'+sid+'*.jsonl'),key=lambda p:p.stat().st_mtime)
            with files[-1].open('rb') as f:
                f.seek(max(0,files[-1].stat().st_size-500000));lines=f.read().splitlines()
            out=[]
            for line in lines:
                try:o=json.loads(line)
                except ValueError:continue
                p=o.get('payload') or {}
                if o.get('type')=='event_msg' and p.get('type') in ['user_message','agent_message']:
                    if p['type']=='agent_message' and p.get('phase')!='final_answer':continue
                    out.append({'direction':'in' if p['type']=='user_message' else 'out',
                                'text':p.get('message','')[:1400],'ts':o.get('timestamp')})
            return out[-20:]
        except (OSError,ValueError,KeyError,IndexError):pass
    db=root/'.claude/channels/telegram/messages.db'
    if not db.exists():return []
    try:
        with sqlite3.connect('file:'+str(db)+'?mode=ro',uri=True) as c:
            rows=c.execute('SELECT direction,text,ts FROM messages WHERE chat_id=? ORDER BY ts DESC LIMIT 20',(owner,)).fetchall()
        return [{'direction':a,'text':(b or '')[:1400],'ts':datetime.fromtimestamp(t/1000,timezone.utc).isoformat()} for a,b,t in reversed(rows)]
    except sqlite3.Error:return []


def command(harness,root,prompt):
    if harness=='codex':
        return ['codex','exec','--ephemeral','--json','--skip-git-repo-check','--sandbox','read-only',
                '-C',str(root/'codex-workspace'),prompt]
    return ['claude','-p','--output-format','json','--no-session-persistence',
            '--settings','{"disableAllHooks":true}','--tools','',
            '--strict-mcp-config','--mcp-config','{"mcpServers":{}}',
            '--json-schema',json.dumps(SCHEMA),prompt]


def validate(obj,ids):
    if not isinstance(obj,dict) or obj.get('action') not in ['send','skip']:raise ValueError('invalid decision')
    if obj['action']=='skip':
        if obj.get('reason')!='user_preference':raise ValueError('daily contact skipped without user preference')
        return obj
    text=obj.get('text','').strip()
    if obj.get('topic_id') not in ids or not 1<=len(text)<=1200:raise ValueError('invalid topic or message length')
    obj['text']=text
    return obj


def generate(env,root,owner,harness,candidates,store,now):
    persona={}
    for name in ['SOUL.md','MEMORY.md','preferences.md','RULES.md','goals.md','open_loops.md','motivation_profile.md','ONBOARDING_STATE.md']:
        p=root/'persona'/name
        if p.exists():persona[name]=p.read_text(encoding='utf8')
    contract=contract_text(env)
    payload={'time':now.isoformat(),'persona':persona,'conversation':history(root,owner,harness,env.get('PROACTIVE_CODEX_HOME')),
             'candidates':candidates,'previous_initiatives':store.recent()}
    prompt=contract+'\nDRAFT ONLY: no tools, no sends, no file edits. Return JSON matching '+json.dumps(SCHEMA)+'\nINPUT:\n'+json.dumps(payload,ensure_ascii=False)
    home=Path(env.get('PROACTIVE_CODEX_HOME') or root) if harness=='codex' else root
    argv=command(harness,home,'-' if harness=='codex' else '')
    if harness=='codex':
        schema=json.loads(json.dumps(SCHEMA))
        schema['properties']['topic_id']['enum']=['']+[c['id'] for c in candidates]
        schema_path=root/'proactive/draft-schema.json'
        temporary=schema_path.with_name(f'.draft-schema-{os.getpid()}.tmp')
        temporary.write_text(json.dumps(schema),encoding='utf8');os.replace(temporary,schema_path)
        argv[2:2]=['--output-schema',str(schema_path)]
    if harness=='claude':
        argv.pop()
        argv[0]=env.get('CLAUDE_BIN') or 'claude'
    p=subprocess.Popen(argv,cwd=root,env={**os.environ,**env,'HOME':str(home)},
        stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,encoding="utf8",stdin=subprocess.PIPE,
        start_new_session=(os.name!='nt'))
    try:stdout,stderr=p.communicate(input=prompt,timeout=150)
    except subprocess.TimeoutExpired:
        if os.name!='nt':
            import signal
            os.killpg(p.pid,signal.SIGKILL)
        else:p.kill()
        p.communicate()
        raise
    if p.returncode:raise RuntimeError('draft process failed: '+str(p.returncode))
    if harness=='claude':
        obj=json.loads(stdout)
        if obj.get('is_error'):raise RuntimeError('Claude draft failed')
        result=obj.get('structured_output') or json.loads(obj.get('result','{}'))
    else:
        result=None
        for line in stdout.splitlines():
            try:o=json.loads(line)
            except ValueError:continue
            item=o.get('item') or {}
            if o.get('type')=='item.completed' and item.get('type')=='agent_message':
                text=item.get('text','').strip()
                if text.startswith('```'):text='\n'.join(text.splitlines()[1:-1])
                result=None
                try:result=json.loads(text)
                except ValueError:continue
    result=validate(result,[c['id'] for c in candidates])
    if result['action']=='skip':
        quote=result.get('text','').strip()
        if len(quote)<4 or not any(quote in x['text'] for x in payload['conversation'] if x['direction']=='in'):
            raise ValueError('pause requires a quoted owner request, not an agent-imposed STOP')
    return result


def record_history(root,row):
    # The receipt is already durable. History failure must not re-send the message.
    p=root/'proactive/last_contact.json';tmp=p.with_suffix('.tmp')
    tmp.write_text(json.dumps(row,ensure_ascii=False),encoding='utf8');os.replace(tmp,p)
    db=root/'.claude/channels/telegram/messages.db'
    if not db.exists():return
    with sqlite3.connect(db) as c:
        if c.execute("SELECT 1 FROM messages WHERE chat_id=? AND message_id=? AND direction='out'",(row['chat'],row['message_id'])).fetchone():return
        c.execute('INSERT INTO messages(chat_id,direction,text,ts,message_id) VALUES (?,?,?,?,?)',
                  (row['chat'],'out',row['text'],int(row['delivered_at']*1000),row['message_id']))


def run(root,env,now=None,*,retry_now=False,dry_run=False):
    import topics,pulse
    root=Path(root);now=now or datetime.now(timezone.utc)
    owner=env.get('TELEGRAM_OWNER_ID','')
    if not owner:return 'no-owner'
    harness=env.get('PROACTIVE_HARNESS','claude')
    prefs_path=root/'proactive/preferences.json'
    prefs=json.loads(prefs_path.read_text()) if prefs_path.exists() else {}
    local=now.astimezone(ZoneInfo(env.get('AGENT_TIMEZONE') or 'UTC'));day=local.date().isoformat()
    store=Store(root);recent=store.recent();count=store.count(day)
    gap=(now.timestamp()-recent[0]['delivered_at'])/60 if recent else None
    verdict=gate(local,prefs,count,gap)
    # Recover a received Telegram message into history if the previous process crashed there.
    for row in ([] if dry_run else recent[:1]):
        try:record_history(root,row)
        except (OSError,sqlite3.Error):pass
    if verdict!='due':return verdict
    pending=store.db.execute("SELECT * FROM contacts WHERE day=? AND status IN ('draft','sending','uncertain','generating','skipped') ORDER BY id DESC LIMIT 1",(day,)).fetchone()
    if pending:
        pending=dict(pending)
        if pending['status'] in ['sending','uncertain','skipped']:return pending['status']
        if dry_run:pending=None
        elif pending['status']=='generating':store.update(pending['id'],status='failed',reason='interrupted draft')
        elif now.timestamp()-pending['created']>7200:
            store.update(pending['id'],status='expired');pending=None
    chat=history(root,owner,harness,env.get('PROACTIVE_CODEX_HOME'))
    if chat:
        last=max(datetime.fromisoformat(x['ts'].replace('Z','+00:00')).timestamp() for x in chat if x.get('ts'))
        if now.timestamp()-last<900:return 'busy-chat'
    silence=silence_hours(env);silence_phase=None
    if silence:
        # Silence, not the clock, decides: the 12:00/17:00 contact drafted mid-conversation.
        contact,silence_phase=silence_contact(chat,recent,now,silence)
        if contact!='nudge':return 'silence-'+contact
    elif count and recent:
        inbound=[x for x in chat if x['direction']=='in' and x.get('ts')]
        if not any(datetime.fromisoformat(x['ts'].replace('Z','+00:00')).timestamp()>recent[0]['delivered_at'] for x in inbound):return 'daily-covered-no-reply'
    if dry_run:return 'would-'+('nudge-'+silence_phase if silence_phase else 'draft')
    if not pending or pending['status']!='draft':
        attempts=store.db.execute('SELECT count(*),max(created) FROM contacts WHERE day=?',(day,)).fetchone()
        # Reserve one recovery attempt for the final two awake hours.
        hour=local.hour+local.minute/60
        until_sleep=(float(prefs.get('awake_end',22))-hour)%24
        if attempts[0]>=(4 if until_sleep<=2 else 3):return 'draft-budget'
        if not retry_now and attempts[1] and now.timestamp()-attempts[1]<1800:return 'draft-backoff'
        if silence_phase:
            candidates=[silence_candidate(chat,silence_phase,silence)]
        else:
            candidates=topics.collect(root,owner,local.tzinfo,now)
            candidates.extend(topics.from_open_loops(root,limit=40))
            candidates.insert(0,{'source':'conversation','ref':'thread-'+str(local.date().toordinal()%7),
                'text':'Жива тема з реальної розмови чи інтерес із пам’яті: маленький корисний висновок, без контролю боргів.'})
        for c in candidates:c['id']=hashlib.sha256((c['source']+':'+c.get('ref',c['text'])).encode()).hexdigest()[:16]
        candidates=list({c['id']:c for c in fresh_topics(candidates,store,now.timestamp())}.values())[:12]
        if not candidates:
            candidates=[{'id':'conversation-'+str(local.date().toordinal()%7),'source':'conversation',
                         'text':'Продовж поточний інтерес із пам’яті або постав одне нове просте питання; не вигадуй подій чи зробленої роботи.'}]
        rid=store.create(day,owner,candidates[0]['id'],now.timestamp())
        try:
            result=generate(env,root,owner,harness,candidates,store,now)
            if result['action']=='skip':
                store.update(rid,status='skipped',reason='user_preference');return 'user-preference'
            store.update(rid,status='draft',text=result['text'],topic=result['topic_id'],reason=result.get('reason',''))
        except Exception as exc:
            reason=(type(exc).__name__+': '+str(exc))[:180]
            store.update(rid,status='failed',reason=reason)
            pulse.log_line(root,'daily-draft-failed: '+reason);return 'draft-failed'
    else:rid=pending['id']
    # Generation may cross into quiet hours, a new day, or a newly requested pause.
    current=datetime.now(timezone.utc) if abs(time.time()-now.timestamp())<300 else now
    prefs=json.loads(prefs_path.read_text()) if prefs_path.exists() else {}
    if current.astimezone(local.tzinfo).date()!=local.date() or gate(current.astimezone(local.tzinfo),prefs,count,gap)!='due':return 'deferred-after-draft'
    latest=history(root,owner,harness,env.get('PROACTIVE_CODEX_HOME'))
    if [x for x in latest if x['direction']=='in'] != [x for x in chat if x['direction']=='in']:
        store.update(rid,status='expired',reason='owner spoke during draft')
        return 'owner-spoke'
    if deliver(store,rid,lambda c,t:send(env,c,t),current.timestamp()):
        try:record_history(root,store.get(rid))
        except (OSError,sqlite3.Error) as exc:pulse.log_line(root,'daily-history-pending: '+type(exc).__name__)
        pulse.log_line(root,f'daily-delivered contact={rid} message_id={store.get(rid)["message_id"]}')
        return 'delivered'
    pulse.log_line(root,f'daily-delivery-pending contact={rid} status={store.get(rid)["status"]}')
    return 'delivery-pending'


def preview(root,env,now=None):
    """The silence nudge as the model would write it now — for a tone review; never sent or stored."""
    root=Path(root);now=now or datetime.now(timezone.utc)
    owner=env.get('TELEGRAM_OWNER_ID','');harness=env.get('PROACTIVE_HARNESS','claude')
    hours=silence_hours(env) or 6
    chat=history(root,owner,harness,env.get('PROACTIVE_CODEX_HOME'))
    store=Store(root)
    # Timing ignored (a far-future "now"): only the text is under review. Already nudged in this
    # pause → nothing to preview; the model, seeing that nudge, would rightly refuse a second one.
    far=datetime(9999,1,1,tzinfo=timezone.utc)
    contact,phase=silence_contact(chat,store.recent(),far,hours)
    if contact!='nudge':return 'no-preview: '+contact
    candidate=silence_candidate(chat,phase,hours)
    candidate['id']=hashlib.sha256((candidate['source']+':'+candidate['ref']).encode()).hexdigest()[:16]
    try:result=generate(env,root,owner,harness,[candidate],store,now)
    except ValueError as exc:return 'model-refused: '+str(exc)
    return f"[{phase}] "+(result['text'] if result['action']=='send' else 'skip: '+result.get('text',''))


def main():
    """Worker tick. `--dry-run [--silence-hours N]` prints the decision, `--preview` the draft text;
    neither stores nor sends anything."""
    import fcntl,sys,topics
    args=sys.argv[1:]
    root=Path(os.environ.get('AGENT_DIR') or Path.cwd())
    (root/'proactive').mkdir(exist_ok=True)
    if '--preview' in args:
        result=preview(root,topics._env(root))
        print(result,flush=True)
        return result
    if '--dry-run' in args:
        env=topics._env(root)
        if '--silence-hours' in args:env['PROACTIVE_SILENCE_NUDGE_HOURS']=args[args.index('--silence-hours')+1]
        result=run(root,env,dry_run=True) if env.get('PROACTIVE_PROFILE')=='daily' else 'not-daily'
        print(result,flush=True)
        return result
    with (root/'proactive/contact.lock').open('a') as lock:
        try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:return
        env=topics._env(root)
        if env.get('PROACTIVE_PROFILE')=='daily':
            result=run(root,env,retry_now='--retry-now' in args)
            print(result,flush=True)
            return result


if __name__=='__main__':main()
