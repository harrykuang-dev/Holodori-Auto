from image_io import read_image
import os,argparse,ctypes as C,json,queue,threading,time,hashlib,shutil
from ctypes import wintypes as W
from holodori.capture import ClientCapture, CaptureFocusLost
from holodori.windows import (
    bind_mouse_api,
    client_geometry,
    enable_dpi_awareness,
    find_window,
    mouse_button,
    move_cursor,
    point_belongs_to_window,
)
from pathlib import Path
import cv2
from perception import Perception
from planner import NEUTRAL_POINT, Planner
from motion import adjusted_point
from fast_followup import select_followup
from session_flow import advance_to_order
from motion_click import choose_motion_food
from guarded_local_relocation import choose_relocated_food
import collections
from supplemental_food import SelectedSupplement
from app_settings import StartHotkey, stop_hotkey_pressed
from game_window import GAME_TITLE
from inference_backend import model_path

class Desktop:
    def __init__(self,title,*,target_fps=20):
        self.u=C.WinDLL('user32',use_last_error=True)
        self.start_hotkey=StartHotkey()
        self.toggle_seen=self.toggle_sequence()
        def bind(lib,name,args,result):
            f=getattr(lib,name);f.argtypes=args;f.restype=result;return f
        bind(self.u,'FindWindowW',[W.LPCWSTR,W.LPCWSTR],W.HWND)
        bind(self.u,'GetForegroundWindow',[],W.HWND)
        bind(self.u,'GetClientRect',[W.HWND,C.POINTER(W.RECT)],W.BOOL)
        bind(self.u,'ClientToScreen',[W.HWND,C.POINTER(W.POINT)],W.BOOL)
        bind(self.u,'GetAsyncKeyState',[C.c_int],C.c_short)
        bind_mouse_api(self.u)
        bind(self.u,'IsWindow',[W.HWND],W.BOOL)
        bind(self.u,'IsIconic',[W.HWND],W.BOOL)
        enable_dpi_awareness()
        enable_dpi_awareness(thread_only=True)
        self.hwnd=find_window(title, user32=self.u)
        if not self.hwnd:raise RuntimeError('Game window not found: '+title)
        if self.u.IsIconic(self.hwnd):raise RuntimeError('Game window minimized: '+title)
        rect=W.RECT()
        if not self.u.GetClientRect(self.hwnd,C.byref(rect)):raise C.WinError(C.get_last_error())
        self.w,self.h=rect.right,rect.bottom
        if self.w<640 or self.h<360 or not 1.65<self.w/self.h<1.90:raise RuntimeError('Use a normal 16:9 game window')
        self._capture=ClientCapture(self.hwnd,target_fps=target_fps)
    def should_stop(self):
        stop_file=os.environ.get('COOKING_STOP_FILE')
        return bool(stop_file and Path(stop_file).exists()) or stop_hotkey_pressed(os.environ.get('COOKING_STOP_KEY','Esc'),self.u.GetAsyncKeyState)
    def toggle_sequence(self):
        path=os.environ.get('COOKING_TOGGLE_FILE')
        if not path:return 0
        try:return int(Path(path).read_text(encoding='ascii'))
        except (OSError,ValueError):return getattr(self,'toggle_seen',0)
    def should_toggle(self):
        if os.environ.get('COOKING_TOGGLE_FILE'):
            count=self.toggle_sequence();changed=(count-self.toggle_seen)%2!=0
            self.toggle_seen=count
            return changed
        return self.start_hotkey.poll(os.environ.get('COOKING_START_KEY','F8'),self.u.GetAsyncKeyState)
    def focused(self):
        return self.u.IsWindow(self.hwnd) and not self.u.IsIconic(self.hwnd) and self.u.GetForegroundWindow()==self.hwnd
    def rect(self):
        rect = client_geometry(self.hwnd, user32=self.u)
        _, _, width, height = rect
        if (width, height) != (self.w, self.h):
            raise RuntimeError('Game window resized or closed; restart the program')
        return rect
    def capture_packet(self,*,after=None,timeout=.12,stop_requested=None):
        try:
            packet=self._capture.read(after=after,timeout=timeout,stop_requested=stop_requested or self.should_stop)
        except (CaptureFocusLost,InterruptedError):
            return None
        if packet is not None and packet.rect[2:] != (self.w,self.h):
            raise RuntimeError('Game window resized or closed; restart the program')
        return packet
    def capture_rect_current(self,rect):
        return rect is not None and self.focused() and self.rect()==rect
    def click(self,x,y,*,capture_rect):
        if self.should_stop() or not self.focused():return False
        if not 0<=x<self.w or not 0<=y<self.h:raise RuntimeError('Click is outside the game')
        if not self.capture_rect_current(capture_rect):return False
        ox,oy,_,_=capture_rect
        point=(ox+x,oy+y)
        if not point_belongs_to_window(self.hwnd, point):
            return False
        cursor_started=time.monotonic()
        move_cursor(point,user32=self.u)
        time.sleep(.025)
        if self.should_stop() or not self.capture_rect_current(capture_rect):return False
        if not point_belongs_to_window(self.hwnd, point):
            return False
        mouse_down_started=time.monotonic()
        mouse_button(True, user32=self.u)
        try:
            time.sleep(.025)
        finally:
            mouse_button(False, user32=self.u)
        self.last_click_profile={'cursor_move_started':cursor_started,'mouse_down_dispatch_started':mouse_down_started,'mouse_up_completed':time.monotonic()}
        return True
    def park_cursor(self,x,y,*,capture_rect):
        if self.should_stop() or not self.capture_rect_current(capture_rect):return False
        if not 0<=x<self.w or not 0<=y<self.h:return False
        ox,oy,_,_=capture_rect
        point=(ox+x,oy+y)
        if not point_belongs_to_window(self.hwnd, point):return False
        move_cursor(point,user32=self.u)
        return True
    def close(self):
        self._capture.close()

from async_recording import Recording
import diagnostic_store as diagnostics

class FrameWriter:
    def __init__(self):
        self.thread=None;self.error=None
        if diagnostics.mode()!='legacy':return
        self.jobs=queue.Queue();self.error=None
        self.thread=threading.Thread(target=self.run,daemon=True);self.thread.start()
    def run(self):
        while True:
            job=self.jobs.get()
            try:
                if job is None:return
                file,frame=job
                if not cv2.imwrite(str(file),frame,[cv2.IMWRITE_JPEG_QUALITY,92] if file.suffix.lower()=='.jpg' else [cv2.IMWRITE_PNG_COMPRESSION,1]):raise RuntimeError('Could not save '+str(file))
            except Exception as e:self.error=e
            finally:self.jobs.task_done()
    def save(self,file,frame):
        if diagnostics.save_frame(file,frame):return
        if self.error:raise self.error
        self.jobs.put((file,frame.copy()))
    def close(self):
        if self.thread is not None:self.jobs.put(None);self.jobs.join();self.thread.join()

def replay(file,model):
    frame=read_image(str(file))
    if frame is None:raise ValueError('Image cannot be read')
    result=model.analyze(frame,fast=True);planner=Planner()
    return {'action':planner.propose(result),'status':planner.status(),'perception':result}

def play(args,model,autostart=False,status_callback=None):
    round_started_at=time.time()
    directory=args.output/('standalone-'+str(int(time.time()*1000)))
    directory.mkdir(parents=True,exist_ok=True)
    desktop=Desktop(args.title,target_fps=args.fps);recording=Recording(desktop,directory,args.fps);writer=FrameWriter()
    planner = Planner(burst_after_dish=args.burst_after_dish)
    print('Ready. Focus the game at its Order screen, then press F8. F8 pauses; Escape exits.',flush=True)
    print('Recording/log directory: '+str(directory.resolve()),flush=True)
    paused=not autostart;fresh_after=time.monotonic();number=0;last_report=0;last_frame=None;started=time.monotonic() if autostart else None;natural_end=False;last_lossless=0;wait_streak=0
    last_click_timestamp=None
    if autostart:print('Continuing the next game automatically.',flush=True)
    if status_callback:status_callback('running' if autostart else 'paused')
    try:
        with diagnostics.open_log(directory/'decisions.jsonl') as log, diagnostics.open_log(directory/'inputs.jsonl') as inputs:
            def write_log(stream, row):
                if hasattr(stream, 'write_record'):
                    stream.write_record(row)
                else:
                    stream.write(json.dumps(row)+'\n');stream.flush()
            while True:
                if desktop.should_stop():break
                if desktop.should_toggle():
                    paused=not paused;fresh_after=time.monotonic();print('Paused' if paused else 'Running',flush=True)
                    if status_callback:status_callback('paused' if paused else 'running')
                    if not paused and started is None:started=time.monotonic()
                if started is not None and time.monotonic()-started>args.seconds:print('Run time limit reached');break
                if not desktop.focused():
                    if not paused:
                        paused=True;print('Focus changed; paused. Return to game and press F8.',flush=True)
                        if status_callback:status_callback('paused')
                if paused:time.sleep(.05);continue
                packet=recording.frame_after(fresh_after)
                if packet is None:
                    packet=recording.latest_packet()
                    if packet is None or (last_click_timestamp is not None and packet[0]<=last_click_timestamp):
                        continue
                    canonical,_,_=model.normalize(packet[1])
                    if model.screen_state.classify(canonical)['phase'] not in ('order','dish_complete','results'):
                        continue
                    static_dialog=True
                else:static_dialog=False
                stamp,frame=packet;last_frame=frame
                begin=time.monotonic()
                perception=model.analyze(frame,fast=True);perception_completed=time.monotonic()
                action=model.supplement.propose(planner,perception,frame);planning_completed=time.monotonic();number+=1
                if static_dialog and action['kind'] not in ('continue','stop'):
                    continue
                followup_base=None
                click_point=(action.get('x'),action.get('y'))
                click_stamp=stamp
                diag_on=diagnostics.active()
                pending_saves=[]
                pending_baseline_followup=None
                decision_profile={'capture':recording.packet_profile(stamp),'frame_age_after_analysis_ms':(time.monotonic()-stamp)*1000,'perception_ms':(perception_completed-begin)*1000,'planner_and_supplement_ms':(planning_completed-perception_completed)*1000}
                if action['kind']=='food':
                    latest_wait_started=time.perf_counter()
                    latest=recording.frame_after(stamp+.05,timeout=.06) or recording.latest_packet()
                    decision_profile['latest_packet_wait_ms']=(time.perf_counter()-latest_wait_started)*1000
                    if latest and latest[0]>stamp:
                        decision_profile['latest_capture']=recording.packet_profile(latest[0])
                        choose_started=time.perf_counter()
                        chosen=choose_motion_food(planner.food_options,model,frame,stamp,latest,planner.inventory,planner.order,supplement=model.supplement)
                        decision_profile['motion_and_validation_ms']=(time.perf_counter()-choose_started)*1000
                        original_choice=chosen
                        relocation_started=time.perf_counter()
                        chosen=choose_relocated_food(chosen,planner.food_options,model,planner,perception,latest,recording.frame_after)
                        if chosen is not original_choice:
                            decision_profile['local_relocation_ms']=(time.perf_counter()-relocation_started)*1000
                        if chosen.get('execution_packet'):
                            latest=chosen['execution_packet']
                            planner.inventory=collections.Counter(chosen['refreshed_inventory'])
                            decision_profile['latest_capture']=recording.packet_profile(latest[0])
                        action=chosen['action'];click_point=chosen['point'];planner.planned=chosen['planned']
                        click_stamp=latest[0]
                        if diag_on:
                            validation_path=directory/f'frame-{number:05}-validated.jpg'
                            pending_saves.append((validation_path,latest[1]))
                            if action['kind']=='wait' and action.get('motion_attempts') and time.monotonic()-last_lossless>=args.diagnostic_lossless_interval:
                                last_lossless=time.monotonic()
                                old_lossless=directory/f'frame-{number:05}-diagnostic-old.png'
                                new_lossless=directory/f'frame-{number:05}-diagnostic-latest.png'
                                pending_saves.append((old_lossless,frame));pending_saves.append((new_lossless,latest[1]))
                                decision_profile['lossless_frames']={'old':str(old_lossless),'latest':str(new_lossless)}
                            for attempt in action.get('motion_attempts',[]):
                                if attempt.get('validation'):attempt['validation']['frame']=str(validation_path)
                        if action['kind']=='food':
                            followup=None if planner.bursting or action.get('source') in ['supplement','local_relocation'] else select_followup(action,perception,planner.inventory)
                            if followup:
                                tracked_followup=adjusted_point(frame,stamp,latest[1],latest[0],(followup['x'],followup['y']),lead=0)
                                if diag_on:
                                    pending_baseline_followup={'decision':number,'kind':'followup_check','stage':'baseline_tracking','accepted':tracked_followup is not None,'label':followup['label'],'point':[followup['x'],followup['y']],'frame_age_ms':round((latest[0]-stamp)*1000),'at':round(time.time()*1000)}
                                if tracked_followup is not None:followup_base=(latest[0],latest[1],tracked_followup)
                    else:
                        action={'kind':'wait','reason':'latest frame unavailable'};planner.planned=None
                if action['kind']=='shuffle':
                    shuffle_packet=recording.latest_packet()
                    shuffle_guard={'minimum_interval_s':5.0,'elapsed_s':time.monotonic()-planner.shuffle_at}
                    if shuffle_packet:
                        shuffle_view,_,_=model.normalize(shuffle_packet[1])
                        shuffle_phase=model.screen_state.classify(shuffle_view)['phase']
                        from shuffle_state import shuffle_state
                        shuffle_guard.update(shuffle_state(shuffle_view,shuffle_phase),capture_age_ms=(time.monotonic()-shuffle_packet[0])*1000)
                    allowed=(shuffle_packet is not None and shuffle_guard.get('ready',False)
                             and shuffle_guard['elapsed_s']>=5.0 and shuffle_guard.get('capture_age_ms',999)<250)
                    action['shuffle_guard']=shuffle_guard
                    if allowed:click_stamp=shuffle_packet[0]
                    else:
                        action={'kind':'wait','reason':'minimum shuffle interval or button not ready','shuffle_guard':shuffle_guard}
                        if diag_on:pending_saves.append((directory/f'frame-{number:05}-stall.jpg',frame))
                if perception.get('phase')=='playing' and action['kind']=='wait':
                    wait_streak+=1
                    if diag_on and (wait_streak==15 or (wait_streak>15 and (wait_streak-15)%30==0)):
                        pending_saves.append((directory/f'frame-{number:05}-stall.jpg',frame))
                else:
                    wait_streak=0
                analysis_ms=round((time.monotonic()-begin)*1000)
                decision_at=round(time.time()*1000)
                status_snapshot=planner.status()
                file=directory/f'frame-{number:05}.jpg'
                def flush_decision_diag():
                    if not diag_on:return
                    for save_path,save_img in pending_saves:writer.save(save_path,save_img)
                    writer.save(file,frame)
                    write_log(log,{'frame':str(file),'at':decision_at,'action':action,'status':status_snapshot,'perception':perception,'analysis_ms':analysis_ms,'timing_diagnostics':decision_profile})
                    if pending_baseline_followup is not None:write_log(inputs,pending_baseline_followup)
                if time.monotonic()-last_report>5:print(json.dumps(status_snapshot),flush=True);last_report=time.monotonic()
                if action['kind']=='stop':
                    flush_decision_diag()
                    natural_end=perception.get('phase') in ['burst','ending','results']
                    print('Gameplay ended or unrecognized screen; stopped.',flush=True)
                    time.sleep(2)
                    final=recording.frame_after(time.monotonic()-.2)
                    if final:
                        last_frame=final[1]
                        final_canonical,_,_=model.normalize(last_frame)
                        final_phase=model.screen_state.classify(final_canonical)['phase']
                        natural_end=natural_end or final_phase in ['burst','ending','results']
                    break
                if not desktop.focused():flush_decision_diag();paused=True;continue
                if action['kind']=='wait':flush_decision_diag();fresh_after=time.monotonic()+.10;continue
                if action.get('source')=='local_relocation' and time.monotonic()-latest[0]>.15:
                    flush_decision_diag()
                    if diag_on:write_log(inputs,{'decision':number,'kind':'relocation_dispatch_rejected','reason':'capture age exceeded 150ms','at':round(time.time()*1000)})
                    planner.planned=None;fresh_after=time.monotonic();continue
                input_started=time.monotonic()
                click_rect=recording.packet_rect(click_stamp)
                if not desktop.click(*click_point,capture_rect=click_rect):
                    flush_decision_diag();paused=True;continue
                last_click_timestamp=desktop.last_click_profile['mouse_down_dispatch_started']
                if action['kind']=='shuffle':
                    neutral=planner.point(perception,*NEUTRAL_POINT)
                    desktop.park_cursor(neutral['x'],neutral['y'],capture_rect=click_rect)
                input_completed=time.monotonic()
                if action['kind']=='shuffle':planner.shuffle_at=desktop.last_click_profile['mouse_down_dispatch_started']
                flush_decision_diag()
                if diag_on:
                    write_log(inputs,{'decision':number,'kind':action['kind'],'label':action.get('label'),'point':list(click_point),'at':round(time.time()*1000),'native_input_diagnostics':desktop.last_click_profile,'latest_frame_age_at_mouse_down_ms':(desktop.last_click_profile['mouse_down_dispatch_started']-latest[0])*1000 if action['kind']=='food' and latest else None,'input_started':input_started,'input_completed':input_completed,'input_ms':(input_completed-input_started)*1000,'frame_age_at_input_start_ms':(input_started-stamp)*1000,'latest_frame_age_at_input_start_ms':(input_started-latest[0])*1000 if action['kind']=='food' and latest else None})
                if action['kind']=='food':
                    planner.commit()
                    if followup_base and desktop.focused():
                        packet2=recording.frame_after(time.monotonic()+.07,timeout=.15)
                        if packet2:
                            point2=adjusted_point(followup_base[1],followup_base[0],packet2[1],packet2[0],followup_base[2],lead=time.monotonic()-packet2[0]+.06,max_extrapolation=8)
                            followup_track_row={'decision':number,'kind':'followup_check','stage':'tracking','accepted':point2 is not None,'frame_age_ms':round((packet2[0]-followup_base[0])*1000)}
                            if point2 is not None:
                                canonical2,top2,scale2=model.normalize(packet2[1]);cx2=round(point2[0]/scale2);cy2=round((point2[1]-top2)/scale2)
                                state2=model.screen_state.classify(canonical2)
                                crop2=canonical2[max(0,cy2-32):min(864,cy2+32),max(0,cx2-32):min(1536,cx2+32)]
                                check2=model.point_classifier.classify([crop2])[0] if model.point_classifier and crop2.size else {}
                                followup_class_row={'decision':number,'kind':'followup_check','stage':'classification','phase':state2['phase'],'order':state2['order'],'expected':action['label'],'prediction':check2}
                                clicked2=False
                                if state2['phase']=='playing' and state2['order']==planner.order and check2.get('label')==action['label'] and check2.get('score',0)>=.995:
                                    clicked2=desktop.click(*point2,capture_rect=recording.packet_rect(packet2[0]))
                                    if clicked2:last_click_timestamp=desktop.last_click_profile['mouse_down_dispatch_started']
                                if diag_on:
                                    write_log(inputs,followup_track_row)
                                    write_log(inputs,followup_class_row)
                                    if clicked2:
                                        file2=directory/f'frame-{number:05}-followup.jpg';writer.save(file2,packet2[1])
                                        write_log(inputs,{'decision':number,'kind':'food','label':action['label'],'point':list(point2),'followup':True,'frame':str(file2),'at':round(time.time()*1000)})
                            elif diag_on:
                                write_log(inputs,followup_track_row)
                fresh_after=time.monotonic()+(.20 if action['kind']=='food' else .80)
    finally:
        from result_reader import collect_result
        round_result={'score':None,'completed_dishes':None,'verified':False,'reason':'no_frame'}
        if last_frame is not None:
            try:last_frame,round_result=collect_result(recording,model,last_frame,natural_end)
            except Exception as error:round_result['reason']='result_reader_error: '+str(error)
        if last_frame is not None:writer.save(directory/'final.jpg',last_frame)
        cleanup_error=None
        for close in (recording.close,writer.close,desktop.close):
            try:close()
            except Exception as error:cleanup_error=cleanup_error or error
        round_result.update(natural_end=natural_end,estimated_completed_dishes=planner.status()['completed'],
                            inference=model.runtime.info if hasattr(model,'runtime') else None,
                            started_at=round_started_at,ended_at=time.time(),
                            duration_s=time.time()-round_started_at)
        if cleanup_error is not None:round_result['cleanup_error']=str(cleanup_error)
        diagnostics.save_round(directory,round_result)
        (directory/'summary.json').write_text(json.dumps({'status':planner.status(),'frames':number,'video':'game.mp4' if recording.video is not None else None,'goal_verified':False,'result':round_result},indent=2),encoding='utf8')
        print('Finished. Review final.jpg and game.mp4. Ten dishes are not assumed from the internal counter.',flush=True)
        if cleanup_error is not None:raise cleanup_error
    return {'directory':str(directory.resolve()),'status':planner.status(),'natural_end':natural_end,'result':round_result}

def load_models(point_model):
    model=Perception(point_model)
    model.supplement=SelectedSupplement(model,model_path('segmenter-positive-surfaces'))
    return model


def main(model=None,status_callback=None):
    parser=argparse.ArgumentParser();parser.add_argument('--replay',type=Path);parser.add_argument('--title',default=GAME_TITLE)
    parser.add_argument('--seconds',type=int,default=300);parser.add_argument('--fps',type=int,default=20)
    parser.add_argument('--output',type=Path,default=Path(__file__).resolve().parent/'runs')
    parser.add_argument('--diagnostic-lossless-interval',type=float,default=2.0,help='Minimum seconds between failed tracking PNG pairs.')
    parser.add_argument('--point-model',default=str(model_path('point-classifier-resnet101')))
    parser.add_argument('--autostart',action='store_true',help='Start after model loading only if the game is foreground.')
    parser.add_argument('--wait-for-focus',action='store_true',help='After an explicit start request, wait for the game foreground.')
    parser.add_argument('--games',type=int,default=5,help='Positive number of games; defaults to five.')
    parser.add_argument('--burst-after-dish', action='store_true', help='Fill the tray with different foods after completing one dish.')
    args=parser.parse_args()
    if args.games<1:parser.error('--games must be positive')
    if args.fps<1:parser.error('--fps must be positive')
    if model is None:model=load_models(args.point_model)
    if args.replay:print(json.dumps(replay(args.replay,model)))
    else:
        session=args.output/('session-'+str(int(time.time()*1000)));session.mkdir(parents=True,exist_ok=True);results=[]
        source=Path(__file__).resolve().parent;fingerprints={}
        for file in sorted(list(source.glob('*.py'))+list(source.rglob('*.png'))):
            relative=file.relative_to(source).as_posix()
            if diagnostics.mode()=='legacy':
                saved=session/'source'/relative;saved.parent.mkdir(parents=True,exist_ok=True)
                shutil.copy2(file,saved)
            fingerprints[relative]=hashlib.sha256(file.read_bytes()).hexdigest()
        for file in sorted((source.parent/'kitchen-assets/textures').glob('*.png')):
            relative='../kitchen-assets/textures/'+file.name
            if diagnostics.mode()=='legacy':
                saved=session/'source/shared-textures'/file.name;saved.parent.mkdir(parents=True,exist_ok=True)
                shutil.copy2(file,saved)
            fingerprints[relative]=hashlib.sha256(file.read_bytes()).hexdigest()
        for filename in [args.point_model,'segmenter-adapted','icon-classifier','segmenter-positive-surfaces']:
            file=model_path(filename)
            if file.exists():
                digest=hashlib.sha256()
                with file.open('rb') as stream:
                    for chunk in iter(lambda:stream.read(1024*1024),b''):digest.update(chunk)
                fingerprints['models/'+file.name]=digest.hexdigest()
        version=hashlib.sha256(json.dumps(fingerprints,sort_keys=True).encode()).hexdigest()[:16]
        (session/'version.json').write_text(json.dumps({'version':version,'files':fingerprints,'requested_games':args.games,'capture_fps':args.fps,'burst_after_dish':args.burst_after_dish},indent=2),encoding='utf8')
        print(f'Fixed-version batch {version}: {args.games} games. Session: {session.resolve()}',flush=True)
        print('Ready. Focus the game at its results, kitchen menu, or Order screen, then press F8. Escape exits.',flush=True)
        if args.wait_for_focus:
            if status_callback:status_callback('waiting_focus')
            while True:
                stop_file=os.environ.get('COOKING_STOP_FILE')
                if stop_file and Path(stop_file).exists():return
                try:
                    desktop=Desktop(args.title,target_fps=args.fps)
                    break
                except RuntimeError as error:
                    if not str(error).startswith(('Game window not found:','Game window minimized:')):raise
                    time.sleep(.1)
        else:
            desktop=Desktop(args.title,target_fps=args.fps)
        ready=False
        try:
            if args.wait_for_focus:
                while not desktop.should_stop():
                    if desktop.focused():
                        if status_callback:status_callback('running')
                        ready=advance_to_order(desktop,model,session/'before-game-1')
                        break
                    time.sleep(.05)
            elif args.autostart and not desktop.should_stop() and desktop.focused():
                ready=advance_to_order(desktop,model,session/'before-game-1')
            while not ready and not args.wait_for_focus:
                if args.autostart and desktop.focused():break
                args.autostart=False
                if desktop.should_stop():break
                if desktop.should_toggle():
                    if desktop.focused():ready=advance_to_order(desktop,model,session/'before-game-1')
                    break
                time.sleep(.05)
        finally:desktop.close()
        if not ready:print('Session start canceled or game was not ready.',flush=True);raise SystemExit(0)
        for game in range(args.games):
            model.recipe_cache=None
            result=play(args,model,autostart=True,status_callback=status_callback);results.append(result)
            (session/'summary.json').write_text(json.dumps({'games':results,'goal_verified':False},indent=2),encoding='utf8')
            if not result['natural_end'] or game+1>=args.games:break
            desktop=Desktop(args.title,target_fps=args.fps)
            try:ready=advance_to_order(desktop,model,session/f'to-game-{game+2}')
            finally:desktop.close()
            if not ready:print('Automatic next-game transition stopped; inspect the game or focus.',flush=True);break

if __name__=='__main__':
    main()
