#!/usr/bin/env python3
"""Event bridge for Eww; existing audio/brightness/MPRIS backends own controls."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from functools import lru_cache
import html
import hashlib
import json
import math
import os
from pathlib import Path
import queue
import re
import signal
import select
import socket
import stat
import subprocess
import sys
import threading
import time
from urllib.parse import urlparse,unquote
from appearance import BASE,load_settings
from niri_events import DesktopFeed, request as niri_request
from i18n import get_language, tr
from eww_input import clean_environment
_environment=clean_environment();os.environ.clear();os.environ.update(_environment)

_HTML_TAG = re.compile(r'<[^>]*>')
_ICON_NAME = re.compile(r'[\w.-]{1,100}')
_VOLUME_PERCENT = re.compile(r'(\d+)%')


def endpoint():
    identity=os.environ.get('NIRI_SOCKET') or os.environ.get('WAYLAND_DISPLAY','default')
    return Path(os.environ.get('XDG_RUNTIME_DIR',f'/run/user/{os.getuid()}'))/('selandia-island-'+hashlib.sha256(identity.encode()).hexdigest()[:20]+'.sock')


def send(action, **values):
    path=endpoint()
    try:
        info=path.lstat()
        if not stat.S_ISSOCK(info.st_mode) or info.st_uid!=os.getuid():return False
        with socket.socket(socket.AF_UNIX,socket.SOCK_DGRAM) as stream:
            stream.settimeout(.25)
            stream.sendto(json.dumps({'action':action,**values}).encode(),str(path))
        return True
    except OSError:return False


def percent(value, *, max_value=100):
    result=float(value)
    if not math.isfinite(result) or not 0<=result<=max_value:raise ValueError('percentage')
    return round(result,1)


def _volume_overamp_caps():
    try:
        import performance_backend
        data = performance_backend.read_audio_overamp()
        return int(data["max_percent"]), float(data["limit"])
    except Exception:
        return 100, 1.0


class Events:
    def __init__(self):
        self.kind='idle';self.until=0;self.details={};self.tray=False;self.notification_id=None
        self.media_dismissed=False;self.timeout=6.0;self.notification_timeout=8.0;self.allow_notification_preview=True

    def receive(self,value,now):
        if not isinstance(value,dict):return
        action=value.get('action')
        if action=='dismiss':
            self.kind='idle';self.until=0;self.tray=False;self.media_dismissed=True;return
        if action=='tray':self.tray=not self.tray;self.kind='tray';self.until=now+12;return
        if action=='show':
            kind=value.get('kind')
            if kind not in ('volume','brightness','media','perf'):return
            if kind=='media':self.media_dismissed=False
            self.kind=kind;self.until=now+(min(4.0,self.timeout) if kind=='perf' else self.timeout);return
        if action=='perf':
            self.kind='perf';self.until=now+min(4.5,self.timeout)
            self.details={k:v for k,v in value.items() if k.startswith('perf_')}
            return
        if action=='notification-close':
            if self.kind=='notification' and self.notification_id==value.get('notification_id'):
                self.kind='idle';self.until=0;self.details={};self.notification_id=None
            return
        if action=='notification':
            if not self.allow_notification_preview:return
            limit=max(4.0,self.notification_timeout)
            duration=value.get('duration',limit)
            if type(duration) not in (int,float) or not math.isfinite(duration) or duration<=0:duration=limit
            self.kind='notification';self.until=now+min(duration,limit)
            self.notification_id=value.get('notification_id')
            app_eyebrow = ' '.join(str(value.get('app_name') or value.get('app') or 'NOTIFICATION').split()).upper()[:36]
            self.details={'title':' '.join(str(value.get('title','')).split())[:160], 'summary':' '.join(html.unescape(_HTML_TAG.sub('',str(value.get('summary','')))).split())[:320], 'notification_app': app_eyebrow or 'NOTIFICATION', 'notification_icon':value.get('icon') if isinstance(value.get('icon'),str) and _ICON_NAME.fullmatch(value['icon']) else 'dialog-information-symbolic'}

    def current(self,now,playing):
        if not playing:self.media_dismissed=False
        if now<self.until:return self.kind
        self.tray=False
        return 'media' if playing and not self.media_dismissed else 'idle'


def call(args):
    result=subprocess.run(args,capture_output=True,text=True,timeout=4,env=dict(os.environ,LC_ALL='C.UTF-8'))
    if result.returncode:raise RuntimeError(result.stderr[-300:])
    return result.stdout


def visible_workspaces(workspaces, output, count):
    items=sorted((item for item in workspaces if item.get('output')==output),key=lambda item:item['idx'])
    active=next((index for index,item in enumerate(items) if item.get('is_active')),0)
    start=max(0,min(active-count//2,len(items)-count))
    return [{'id':item['id'],'name':str(item.get('name') or item['idx'])[:12],
             'active':bool(item.get('is_active'))} for item in items[start:start+count]]


@lru_cache(maxsize=128)
def application_name(app_id):
    """Resolve desktop names without executing their commands or expanding markup."""
    try:
        from gi.repository import Gio
        try:
            import gi
            gi.require_version('GioUnix','2.0')
            from gi.repository import GioUnix
            desktop=GioUnix.DesktopAppInfo
        except (ImportError,ValueError):desktop=Gio.DesktopAppInfo
        app=desktop.new(app_id if app_id.endswith('.desktop') else app_id+'.desktop')
        if app:return app.get_display_name()
        for entry in Gio.AppInfo.get_all():
            if (entry.get_id() or '').removesuffix('.desktop').casefold()==app_id.casefold() or (
                    isinstance(entry,desktop) and (entry.get_startup_wm_class() or '').casefold()==app_id.casefold()):
                return entry.get_display_name()
    except (ImportError,TypeError,RuntimeError):pass
    return app_id.rsplit('.',1)[-1] or app_id


def focused_application(window):
    def plain(value,limit):
        return ' '.join(''.join(c for c in value if c.isprintable() or c.isspace()).split())[:limit] if isinstance(value,str) else ''
    if not isinstance(window,dict):
        return {'app_name':tr('Desktop','桌面'),'window_title':tr('No focused window','没有当前窗口'),'app_id':'','window_id':None}
    app_id=plain(window.get('app_id'),160);title=plain(window.get('title'),512)
    name=plain(application_name(app_id),160) if app_id else ''
    return {'app_name':name or title or tr('Unknown application','未知应用'),
            'window_title':title or name or tr('Unknown application','未知应用'),
            'app_id':app_id,'window_id':window.get('id')}


def desktop_values(snapshot, outputs):
    if not snapshot['available']:
        return dict(desktop_available=False,app_name=tr('Unavailable','不可用'),window_title=tr('Focused application unavailable','当前应用不可用'),app_id='',window_id=None,
                    workspaces={key:[] for key in outputs})
    return {'desktop_available':True,**focused_application(snapshot['window']),
            'workspaces':{key:visible_workspaces(snapshot['workspaces'],key,5 if (data.get('logical') or {}).get('width',0)>=1300 else 3)
                          for key,data in outputs.items()}}


def sample_audio():
    values={}
    try:
        volume=_VOLUME_PERCENT.search(call(['pactl','get-sink-volume','@DEFAULT_SINK@']))
        mute=call(['pactl','get-sink-mute','@DEFAULT_SINK@']).strip()
        if not volume or mute not in ('Mute: yes','Mute: no'):raise ValueError('audio state')
        values.update(volume=int(volume.group(1)),has_audio=True,muted=mute=='Mute: yes')
    except (OSError,ValueError,RuntimeError,subprocess.SubprocessError):values.update(has_audio=False,volume=0,muted=False)
    return values


def sample_media():
    values={'media':False,'playing':False,'player':'','title':'','cover':'',
            'can_next':False,'can_previous':False,'can_toggle':False}
    selected=None
    try:
        import media_backend
        state=media_backend.read_state();selected=state['selected']
        values.update(media=bool(selected),playing=bool(selected and selected['status']=='Playing'),
                      player=selected['id'] if selected else '',title=selected['title'] or selected['identity'] if selected else '',
                      cover='',progress=0,has_progress=False)
        values.update(can_next=bool(selected and selected['can_next']),can_previous=bool(selected and selected['can_previous']),
                      can_toggle=bool(selected and selected['can_pause' if selected['status']=='Playing' else 'can_play']))
        if selected:
            parsed=urlparse(selected['art_url']);cover=Path(unquote(parsed.path))
            if parsed.scheme=='file' and parsed.netloc in ('','localhost') and cover.is_file() and cover.stat().st_size<=20*1024*1024:values['cover']=str(cover)
    except (OSError,ValueError,RuntimeError,subprocess.SubprocessError):pass
    return values,selected


def sample_battery():
    values={}
    battery=next(Path('/sys/class/power_supply').glob('BAT*/capacity'),None)
    try:values['battery']=battery.read_text().strip()+'%' if battery else ''
    except OSError:values['battery']=''
    return values


def sample_bluetooth():
    try:
        import bluetooth_backend
        st = bluetooth_backend.read_state()
        adapter = st.get('adapter')
        if not st.get('available') or not adapter:
            return {'bt_on': False, 'bt_icon': '󰂲', 'bt_tooltip': tr('Bluetooth unavailable', '蓝牙不可用')}
        powered = bool(adapter.get('powered'))
        connected = [d for d in st.get('devices', []) if d.get('connected')]
        if not powered:
            return {'bt_on': False, 'bt_icon': '󰂲', 'bt_tooltip': tr('Bluetooth off · Right-click to enable', '蓝牙已关闭 · 右键开启')}
        if connected:
            names = ', '.join(d.get('name') or d.get('address', '') for d in connected[:3])
            return {'bt_on': True, 'bt_icon': f'󰂱 {len(connected)}', 'bt_tooltip': tr('Connected: ', '已连接：') + names}
        return {'bt_on': True, 'bt_icon': '󰂯', 'bt_tooltip': tr('Bluetooth on · Right-click to disable', '蓝牙已开启 · 右键关闭')}
    except Exception:
        return {'bt_on': False, 'bt_icon': '󰂲', 'bt_tooltip': tr('Bluetooth', '蓝牙')}


def sample_brightness():
    import brightness
    data = brightness.read_state()
    device = next((item for item in data['devices'] if item['available']), None)
    return {'has_brightness': bool(device), 'brightness': device['percent'] if device else 0,
            'brightness_id': device['id'] if device else ''}


def sample_performance():
    try:
        import performance_backend
        return performance_backend.bar_payload()
    except Exception:
        return {
            'perf_mode': 'balanced', 'perf_icon': '󰾅',
            'perf_label': tr('Bal', '平衡'), 'perf_title': tr('Balanced', '平衡模式'),
            'perf_desc': '', 'perf_auto': True, 'perf_auto_tag': 'AUTO',
            'perf_tooltip': tr('Performance mode', '性能模式'),
        }


def sample_gamemode_active():
    try:
        import performance_backend
        return {'_gamemode_active': bool(performance_backend._probe_gamemode()[1])}
    except Exception:
        return {'_gamemode_active': False}


def _read_bar_prefs():
    defaults = {
        'bar_show_perf': True,
        'bar_show_telemetry': True,
        'bar_show_network': True,
        'bar_show_bt': True,
        'bar_show_tray': True,
        'island_clock_24h': True,
        'island_show_date': True,
        'island_timeout_sec': 6,
        'notif_island_preview': True,
        'volume_max': _volume_overamp_caps()[0],
    }
    try:
        import frontend_state
        data = frontend_state.export_all()
        defaults['bar_show_perf'] = bool(data.get('desktop.bar_show_perf', True))
        defaults['bar_show_telemetry'] = bool(data.get('desktop.bar_show_telemetry', True))
        defaults['bar_show_network'] = bool(data.get('desktop.bar_show_network', True))
        defaults['bar_show_bt'] = bool(data.get('desktop.bar_show_bt', True))
        defaults['bar_show_tray'] = bool(data.get('desktop.bar_show_tray', True))
        defaults['island_clock_24h'] = bool(data.get('desktop.island_clock_24h', data.get('prefs.clock_24h', True)))
        defaults['island_show_date'] = bool(data.get('desktop.island_show_date', True))
        defaults['island_timeout_sec'] = max(2, min(12, int(data.get('desktop.island_timeout_sec', 6) or 6)))
        defaults['notif_island_preview'] = bool(data.get('notif.island_preview', True))
    except Exception:
        pass
    return defaults


def metrics_values(data):
    """Turn MetricsSampler output into compact, localized bar strings."""
    from metrics import format_bytes, format_rate
    cpu=data.get('cpu_percent'); memory=data.get('memory') or {}; network=data.get('network') or {}
    temperatures=[item for item in (data.get('temperatures') or []) if item.get('celsius') is not None]
    hottest=max(temperatures,key=lambda item:item['celsius']) if temperatures else None
    cpu_temp=next((item for item in temperatures
                   if any(token in str(item.get('name','')).lower()
                          for token in ('cpu','package','tctl','core'))),None)
    display_temp=cpu_temp or hottest
    gpus=data.get('gpus') or []
    measured=[item for item in gpus if item.get('percent') is not None]
    gpu=max(measured,key=lambda item:item['percent']) if measured else (gpus[0] if gpus else None)
    down=network.get('down_bps'); up=network.get('up_bps'); interface=network.get('interface') or ''
    memory_percent=memory.get('percent')
    gpu_detail=('GPU ' + str(gpu.get('name') or '') +
                (f" {gpu.get('percent'):.0f}%" if gpu and gpu.get('percent') is not None else ' —%') +
                (f" · {gpu.get('temperature'):.0f}°C" if gpu and gpu.get('temperature') is not None else '')) if gpu else 'GPU —'
    return {
        'cpu_text': f'{cpu:.0f}%' if cpu is not None else '—',
        'memory_text': f'{memory_percent:.0f}%' if memory_percent is not None else '—',
        'network_text': (f'↓{format_rate(down)} ↑{format_rate(up)}'
                         if down is not None or up is not None else '—'),
        'temperature_text': f"{display_temp['celsius']:.0f}°C" if display_temp else '—',
        'gpu_text': (f"{gpu.get('percent'):.0f}%" if gpu and gpu.get('percent') is not None
                     else f"{gpu.get('temperature'):.0f}°C" if gpu and gpu.get('temperature') is not None else '—'),
        'metrics_available': any(value is not None for value in (cpu, memory_percent)),
        'metrics_detail': ' · '.join(part for part in (
            f"CPU {cpu:.0f}%" if cpu is not None else 'CPU —',
            (f"RAM {memory_percent:.0f}% ({format_bytes(memory.get('used'))} / {format_bytes(memory.get('total'))})"
             if memory_percent is not None else 'RAM —'),
            (f"NET {interface or '—'} ↓{format_rate(down)} ↑{format_rate(up)}"),
            (f"TEMP {display_temp['name']} {display_temp['celsius']:.0f}°C" if display_temp else 'TEMP —'),
            gpu_detail) if part),
    }


def listen():
    path=endpoint();stopping=threading.Event();events=queue.Queue();policy=Events()
    def stop(*_):stopping.set()
    for sig in (signal.SIGTERM,signal.SIGINT):signal.signal(sig,stop)
    stream=socket.socket(socket.AF_UNIX,socket.SOCK_DGRAM)
    if path.exists():
        info=path.lstat()
        if info.st_uid!=os.getuid() or not stat.S_ISSOCK(info.st_mode):raise RuntimeError('untrusted island socket')
        # A live bridge must never be silently replaced.
        probe=socket.socket(socket.AF_UNIX,socket.SOCK_DGRAM)
        try:probe.sendto(b'{}',str(path));raise RuntimeError('island bridge already active')
        except ConnectionRefusedError:path.unlink()
        finally:probe.close()
    stream.bind(str(path));os.chmod(path,0o600);stream.setblocking(False)
    monitor = audio_changes = media_changes = feed = None
    snapshot_path = path.with_suffix('.json')
    try:
        from notification_events import NotificationFeed
        monitor=NotificationFeed(events,stopping,base=BASE);monitor.thread.start()
        bar_prefs=_read_bar_prefs()
        policy.timeout=float(bar_prefs['island_timeout_sec'])
        policy.allow_notification_preview=bool(bar_prefs['notif_island_preview'])
        state={'kind':'idle','width':96,'open':False,'title':'','summary':'','cover':'','can_next':False,'can_previous':False,'can_toggle':False,'media':False,'playing':False,
               'player':'','progress':0,'has_progress':False,'volume':0,'has_audio':False,'muted':False,'brightness':0,
               'has_brightness':False,'notification_icon':'dialog-information-symbolic','notification_app':'NOTIFICATION','clock':'','clock_short':'','clock_time':'','clock_date':'',**focused_application(None),'workspaces':{},'network':'','battery':'','bt_on':False,'bt_icon':'󰂲','bt_tooltip':tr('Bluetooth','蓝牙'),'reduced':False,'tray':False,
               **sample_performance(),
               'bar_show_perf':bar_prefs['bar_show_perf'],'bar_show_telemetry':bar_prefs['bar_show_telemetry'],
               'bar_show_network':bar_prefs['bar_show_network'],'bar_show_bt':bar_prefs['bar_show_bt'],
               'bar_show_tray':bar_prefs['bar_show_tray'],'island_show_date':bar_prefs['island_show_date'],
               'volume_max':bar_prefs['volume_max'],
               'cpu_text':'—','memory_text':'—','network_text':'—','temperature_text':'—','gpu_text':'—',
               'metrics_detail':'', 'metrics_available':False}
        from metrics import MetricsSampler
        sampler=MetricsSampler(detailed=False, enable_nvidia=False)
        sampler.prime()
        # A short deliberate warmup makes the first bar values real rates instead of
        # a dash; this runs once before the event loop, not every frame.
        time.sleep(.18)

        def sample_metrics():
            return metrics_values(sampler.sample())
        state.update(sample_metrics())
        from audio_events import AudioChanges
        from media_events import MediaChanges,RefreshGate,PlaybackClock
        import performance_backend as perf_mod
        dyn_controller=perf_mod.DynamicModeController()
        fg_mute_controller=perf_mod.ForegroundGameMuteController()
        focused_raw_window=None;gm_active=False;dyn_eval_at=0;fg_mute_at=0
        audio_changes=AudioChanges(stopping);media_changes=MediaChanges(stopping)
        audio_gate=RefreshGate(audio_changes.changed,interval=120);media_gate=RefreshGate(media_changes.changed,interval=120)
        battery_gate=RefreshGate(interval=30);bt_gate=RefreshGate(interval=10);perf_gate=RefreshGate(interval=15);gm_gate=RefreshGate(interval=5);metrics_gate=RefreshGate(interval=3);playback=PlaybackClock()
        # Only an explicit brightness preview requests this potentially slow DDC read.
        brightness_gate=RefreshGate(interval=float('inf'));brightness_gate.changed.clear()
        brightness_gate.fallback=float('inf')
        audio_changes.thread.start();media_changes.thread.start()
        last='';previous_audio=None;settings_at=0;snapshot_at=0;title_at=0;progress_at=0;monitors_refresh_at=0
        desktop_version=-1;outputs_version=0;clock_key=None
        last_frame=time.monotonic();frame_interval=1/60;width_tau=.055
        try:monitors=niri_request('Outputs')
        except (OSError,ValueError,RuntimeError):monitors={}
        feed=DesktopFeed(stopping);feed.thread.start()
        with ThreadPoolExecutor(max_workers=3) as pool:
            while not stopping.is_set():
                now=time.monotonic()
                while True:
                    try:
                        value=json.loads(stream.recv(8192))
                        if isinstance(value,dict):events.put(value)
                    except BlockingIOError:break
                    except ValueError:continue
                while not events.empty():
                    value=events.get_nowait();policy.receive(value,now)
                    if value.get('action') in ('show','tray','dismiss','perf','reload-prefs'):settings_at=0
                    if value.get('action')=='perf':
                        state.update({k:v for k,v in value.items() if k.startswith('perf_')})
                        perf_gate.changed.set()
                    if value.get('action')=='show' and value.get('kind')=='volume':audio_changes.changed.set()
                    if value.get('action')=='show' and value.get('kind')=='media':media_changes.changed.set()
                    if value.get('action')=='show' and value.get('kind')=='brightness':
                        brightness_gate.changed.set()
                    if value.get('action') in ('light-state','notification-policy'):state.update(value['values'])
                for name,gate,function in (('audio',audio_gate,sample_audio),('media',media_gate,sample_media),('battery',battery_gate,sample_battery),('bluetooth',bt_gate,sample_bluetooth),('perf',perf_gate,sample_performance),('gamemode',gm_gate,sample_gamemode_active),('metrics',metrics_gate,sample_metrics),('brightness',brightness_gate,sample_brightness)):
                    try:
                        values=gate.take()
                        if values is not None:
                            if name=='gamemode':
                                gm_active=bool(values.get('_gamemode_active',False))
                                continue
                            if name=='media':
                                values,player=values;playback.set(player);progress_at=0
                                state['media_title']=values.get('title','')
                            if name=='audio':
                                current_audio=(values['volume'],values['muted']) if values.get('has_audio') else None
                                if current_audio is not None and previous_audio is not None and current_audio!=previous_audio:
                                    policy.receive({'action':'show','kind':'volume'},now)
                                previous_audio=current_audio
                            state.update(values)
                    except Exception as error:
                        print(str(error), file=sys.stderr)
                    gate.start(now,pool,function)
                if now>=progress_at:
                    state.update(playback.values(now));progress_at=now+1
                next_version, snap = feed.snapshot_if_changed(desktop_version)
                if snap is not None:
                    desktop_version = next_version
                    ws_outputs = {w.get('output') for w in snap.get('workspaces', []) if w.get('output')}
                    outputs_changed = feed.outputs_version != outputs_version
                    if (outputs_changed or (ws_outputs and ws_outputs != set(monitors.keys()))) and now >= monitors_refresh_at:
                        outputs_version = feed.outputs_version
                        monitors_refresh_at = now + 2.0
                        try:
                            refreshed = niri_request('Outputs')
                            if isinstance(refreshed, dict) and refreshed:
                                monitors = refreshed
                        except (OSError, ValueError, RuntimeError):
                            pass
                    focused_raw_window = snap.get('window') if snap.get('available') else None
                    desktop=desktop_values(snap,monitors)
                    # Terminal progress often rewrites titles many times per second.
                    # Preserve immediate focus changes; coalesce a window's tooltip.
                    same_window=(desktop['window_id'],desktop['app_id'],desktop['desktop_available'])==(state['window_id'],state['app_id'],state.get('desktop_available',False))
                    if same_window and now<title_at:
                        desktop['window_title']=state['window_title'];desktop['app_name']=state['app_name']
                    elif desktop['window_title']!=state['window_title'] or not same_window:
                        title_at=now+1
                    state.update(desktop)
                if now>=dyn_eval_at:
                    dyn_eval_at=now+1.0
                    try:
                        auto_switched=dyn_controller.observe(focused_raw_window,gamemode_active=gm_active,now=now)
                        if auto_switched is not None:
                            payload=perf_mod.bar_payload()
                            state.update(payload)
                            policy.receive({'action':'perf',**payload},now)
                    except Exception as error:
                        print(str(error), file=sys.stderr)
                if desktop_version>=0 and (snap is not None or now>=fg_mute_at):
                    fg_mute_at=now+0.25
                    try:
                        mute_action=fg_mute_controller.observe(focused_raw_window,now=now)
                        if mute_action is not None:
                            pool.submit(perf_mod._apply_wallpaper_game_mute,mute_action)
                    except Exception as error:
                        print(str(error), file=sys.stderr)
                if now>=settings_at:
                    state['reduced']=load_settings()['reduced_motion']
                    bar_prefs=_read_bar_prefs()
                    policy.timeout=float(bar_prefs['island_timeout_sec'])
                    policy.allow_notification_preview=bool(bar_prefs['notif_island_preview'])
                    state.update({
                        'bar_show_perf':bar_prefs['bar_show_perf'],
                        'bar_show_telemetry':bar_prefs['bar_show_telemetry'],
                        'bar_show_network':bar_prefs['bar_show_network'],
                        'bar_show_bt':bar_prefs['bar_show_bt'],
                        'bar_show_tray':bar_prefs['bar_show_tray'],
                        'island_show_date':bar_prefs['island_show_date'],
                        'volume_max':bar_prefs['volume_max'],
                    })
                    settings_at=now+5
                kind=policy.current(now,state['playing']);state.update(kind=kind,open=kind!='idle',tray=policy.tray)
                if kind=='notification':state.update(policy.details)
                elif kind=='perf':
                    state['title']=state.get('perf_title', tr('Performance', '性能模式'))
                    state['summary']=state.get('perf_desc', '')
                elif kind=='media':state['title']=state.get('media_title','')
                elif kind in ('volume','brightness'):
                    state['title']=tr('Volume','音量') if kind=='volume' else tr('Brightness','亮度')
                    if not state['has_audio' if kind=='volume' else 'has_brightness']:state['title']+=' · '+tr('Unavailable','不可用')
                    elif kind=='volume' and state['muted']:state['title']+=' · '+tr('Muted','已静音')
                    else:state['title']+=' · '+str(round(state[kind]))+'%'
                target=460 if state['open'] else 96
                if state['reduced']:
                    state['width']=target
                else:
                    # Time-based smoothing keeps the same perceived duration on
                    # 60/120/144 Hz panels instead of stepping once per 40 ms.
                    elapsed=max(0.0,min(.05,now-last_frame))
                    alpha=1-math.exp(-elapsed/width_tau)
                    state['width']=round(state['width']+(target-state['width'])*alpha)
                    if abs(state['width']-target)<=3:state['width']=target
                last_frame=now
                clock=datetime.now()
                lang=get_language()
                use_24h=bool(bar_prefs.get('island_clock_24h',True))
                minute_key=(clock.year,clock.month,clock.day,clock.hour,clock.minute,lang,use_24h,bar_prefs.get('island_show_date',True))
                if minute_key!=clock_key:
                    clock_key=minute_key
                    t_fmt='%H:%M' if use_24h else '%I:%M %p'
                    t_str=clock.strftime(t_fmt)
                    d_str=(tr(clock.strftime('%a %m.%d'), f"{clock.month}月{clock.day}日 · 周{'一二三四五六日'[clock.weekday()]}")
                           if bar_prefs.get('island_show_date',True) else '')
                    state.update(clock=clock.strftime('%a %m.%d ' + t_fmt),clock_short=t_str,
                        clock_time=t_str,clock_date=d_str)
                state.update(bridge_pid=os.getpid(),heartbeat=int(now))
                # Heartbeats belong to the supervisor snapshot, not the UI stream:
                # changing them made Eww re-evaluate every binding once a second.
                visible=json.dumps({key:value for key,value in state.items() if key not in ('bridge_pid','heartbeat')},ensure_ascii=False)
                changed=visible!=last
                if changed:
                    print(visible,flush=True);last=visible
                if changed or now>=snapshot_at:
                    encoded=json.dumps(state,ensure_ascii=False)
                    temporary=snapshot_path.with_suffix(f'.{os.getpid()}.partial')
                    fd=os.open(temporary,os.O_WRONLY|os.O_CREAT|os.O_TRUNC,0o600)
                    with os.fdopen(fd,'w',encoding='utf-8') as handle:
                        handle.write(encoded)
                    os.replace(temporary,snapshot_path)
                    snapshot_at=now+2
                # A bounded local snapshot lets controls pin the displayed player/device.
                select.select([stream],[],[],frame_interval if state['width']!=target else .5)
    finally:
        stream.close();path.unlink(missing_ok=True);snapshot_path.unlink(missing_ok=True)
        stopping.set()
        if monitor is not None:
            monitor.close();monitor.thread.join(timeout=3)
        if feed is not None:
            feed.thread.join(timeout=2)
        if audio_changes is not None:
            audio_changes.close();audio_changes.thread.join(timeout=3)
        if media_changes is not None:
            media_changes.close();media_changes.thread.join(timeout=3)


def main():
    action=sys.argv[1]
    if action=='listen':listen();return
    if action=='show':
        if len(sys.argv)!=3 or sys.argv[2] not in ('volume','brightness','media','perf'):raise ValueError('show kind')
        return 0 if send('show',kind=sys.argv[2]) else 1
    if action in ('dismiss','tray'):send(action);return
    if action=='perf-cycle':
        import performance_backend
        performance_backend.cycle_mode(1)
        send('perf', **performance_backend.bar_payload())
        return
    if action=='perf-step':
        import performance_backend
        direction=sys.argv[2] if len(sys.argv)>2 else 'up'
        performance_backend.cycle_mode(-1 if direction=='up' else 1)
        send('perf', **performance_backend.bar_payload())
        return
    if action=='perf-set':
        import performance_backend
        source=sys.argv[3] if len(sys.argv)>3 and sys.argv[3] in ('manual','auto') else 'manual'
        performance_backend.set_mode(sys.argv[2], source=source)
        send('perf', **performance_backend.bar_payload())
        return
    if action=='perf-restore-auto':
        import performance_backend
        performance_backend.restore_auto_mode()
        send('perf', **performance_backend.bar_payload())
        return
    if action=='perf-toggle-auto':
        import performance_backend
        performance_backend.toggle_auto()
        send('perf', **performance_backend.bar_payload())
        return
    if action=='reload-prefs':
        send('reload-prefs')
        return
    if action=='workspace':
        niri_request({'Action':{'FocusWorkspace':{'reference':{'Id':int(sys.argv[2])}}}});return
    if action=='workspace-step':
        direction=sys.argv[2]
        if direction=='up':niri_request({'Action':{'FocusWorkspaceUp':{}}})
        elif direction=='down':niri_request({'Action':{'FocusWorkspaceDown':{}}})
        else:raise ValueError('workspace-step direction')
        return
    if action=='volume-step':
        direction=sys.argv[2]
        _max_pct, limit = _volume_overamp_caps()
        if direction=='up':call(['wpctl','set-volume','-l',f'{limit:.1f}','@DEFAULT_AUDIO_SINK@','5%+'])
        elif direction=='down':call(['wpctl','set-volume','@DEFAULT_AUDIO_SINK@','5%-'])
        else:raise ValueError('volume-step direction')
        send('show',kind='volume');return
    if action=='toggle-wifi':
        current=call(['nmcli','radio','wifi']).strip().lower()
        call(['nmcli','radio','wifi','off' if current=='enabled' else 'on']);return
    if action=='toggle-bluetooth':
        import bluetooth_backend
        st=bluetooth_backend.read_state()
        adapter=st.get('adapter')
        if adapter and adapter.get('path'):
            bluetooth_backend.set_power(adapter['path'],not adapter.get('powered',False))
        return
    if action=='media-quick':
        call(['playerctl','play-pause']);send('show',kind='media');return
    state=json.loads(endpoint().with_suffix('.json').read_text())
    if action=='volume':
        max_pct, _limit = _volume_overamp_caps()
        requested=percent(sys.argv[2], max_value=max_pct)
        # Eww scales emit onchange for model updates as well as user drags.
        # Equal values are refreshes, not user intent; never reset mixer state.
        if not state['has_audio'] or abs(requested-state['volume'])<.6:return
        call(['pactl','set-sink-volume','@DEFAULT_SINK@',str(requested)+'%']);send('show',kind='volume')
    elif action=='brightness':
        import brightness
        requested=percent(sys.argv[2])
        if not state['has_brightness'] or abs(requested-state['brightness'])<.6:return
        brightness.set_percent(state['brightness_id'],requested);send('show',kind='brightness')
    elif action=='media':
        import media_backend
        requested=sys.argv[2]
        if requested=='play-pause':requested='pause' if state['playing'] else 'play'
        media_backend.action(state['player'],requested);send('show',kind='media')
    else:raise ValueError('action')


if __name__=='__main__':
    try:sys.exit(main())
    except (OSError,ValueError,KeyError,RuntimeError,subprocess.SubprocessError) as error:
        print(str(error),file=sys.stderr);sys.exit(1)
