from holodori.diagnostic_io import (
    ArchiveEntry,
    GITHUB_ISSUE_ARCHIVE_LIMIT,
    build_bounded_diagnostic_zip,
    cleanup_staging_dir,
    collect_environment_metadata,
    encode_jpeg,
    lower_thread_priority,
    normalize_jpeg_arcname,
    prune_old_archives,
    scrub_user_paths,
    staging_archive_path,
    stop_worker_queue,
)
from holodori.storage import write_bytes
from collections import Counter, OrderedDict
import io
import hashlib
import json
import os
from pathlib import Path
import platform
import queue
import shutil
import threading
import time

MAX_ARCHIVE_BYTES = GITHUB_ISSUE_ARCHIVE_LIMIT
IMAGE_BYTES = 16_000_000
MAX_IMAGE_BYTES = 220_000
_active = None


def mode():
    return os.environ.get('COOKING_DIAGNOSTICS', 'legacy')


def active():
    return _active is not None or mode() == 'legacy'


class Log(io.TextIOBase):
    def __init__(self, path):
        self.path = path

    def writable(self):return True

    def write(self, text):
        if _active is not None:_active.log(self.path, text)
        return len(text)

    def write_record(self, row):
        if _active is not None:_active.log_record(self.path, row)

    def flush(self):pass


def open_log(path):
    if mode() == 'legacy':return Path(path).open('w', encoding='utf8')
    return Log(path)


def save_frame(path, frame):
    if mode() == 'legacy':return False
    if _active is not None:_active.offer_frame(path, frame)
    return True


def save_round(directory,report):
    if _active is not None:return _active.save_round(directory,report)
    if mode()=='legacy':
        path=Path(directory)/'result.json'
        path.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf8')


def configure(root, enabled, **details):
    global _active
    os.environ['COOKING_DIAGNOSTICS'] = 'compact' if enabled else 'off'
    _active = Store(root, details) if enabled else None
    return _active


class Store:
    def __init__(self, root, details=None):
        self.root = Path(root).resolve()
        self._root_str = str(self.root)
        self._root_posix = self.root.as_posix()
        self.details = dict(details or {})
        self.details.update(
            component='cooking',
            python=platform.python_version(),
            system=platform.platform(),
            processor=platform.processor(),
            environment=collect_environment_metadata(),
            started_at=time.time(),
        )
        self.root.mkdir(parents=True,exist_ok=True)
        self.trace_file=(self.root/'trace.jsonl').open('ab')
        self.event_file=(self.root/'inputs.jsonl').open('ab')
        self.round_file=(self.root/'round-results.jsonl').open('ab')
        self.trace_size = self.event_size = 0
        self.images = OrderedDict();self.image_size = 0
        self.final_images={};self.media_order=OrderedDict();self.game_stats={};self.round_count=0
        self.lock = threading.Lock();self.jobs = queue.Queue(maxsize=2)
        self.dropped = Counter();self.counts = Counter();self.waits = Counter()
        self.labels = {};self.last_regular = 0;self.closed = False
        self.archives = []
        self._stop_event = threading.Event()
        self.thread = threading.Thread(target=self.encode, daemon=True);self.thread.start()

    def relative(self, path):
        raw = str(path)
        prefix = self._root_str
        if raw.startswith(prefix) and (len(raw) == len(prefix) or raw[len(prefix)] in ('\\', '/')):
            return raw[len(prefix):].lstrip('\\/').replace('\\', '/')
        posix = self._root_posix
        if raw.startswith(posix) and (len(raw) == len(posix) or raw[len(posix)] == '/'):
            return raw[len(posix):].lstrip('/')
        try:return Path(path).resolve().relative_to(self.root).as_posix()
        except ValueError:return Path(path).name

    def scrub(self, value):
        return scrub_user_paths(
            value,
            root=self.root,
            root_label='session',
            user_placeholder='<user>',
            match_windows_users=True,
        )

    def log(self, path, text):
        for line in text.splitlines():
            if not line:continue
            try:row=json.loads(line)
            except ValueError:row={'message':line}
            self.log_record(path, row)

    def log_record(self, path, row):
        stream=self.relative(path)
        data=json.dumps(self.scrub({'stream':stream,'data':row}),ensure_ascii=False,separators=(',',':')).encode('utf8')+b'\n'
        critical=Path(path).name=='inputs.jsonl' or 'transitions' in stream
        with self.lock:
            if self.closed:raise ValueError('Diagnostic store is closed')
            target=self.event_file if critical else self.trace_file
            target.write(data);target.flush()
            attr='event_size' if critical else 'trace_size'
            setattr(self,attr,getattr(self,attr)+len(data))
            action=row.get('action') or {}
            if action:
                kind=action.get('kind','unknown');self.counts[kind]+=1
                if kind=='wait':self.waits[action.get('reason','unknown')]+=1
                label=action.get('label')
                if label:
                    metric=self.labels.setdefault(label,{'decisions':0,'analysis_ms':0})
                    metric['decisions']+=1;metric['analysis_ms']+=row.get('analysis_ms',0)
            game=next((part for part in stream.split('/') if part.startswith('standalone-')),None)
            if game:
                stats=self.game_stats.setdefault(game,{'actions':Counter(),'wait_reasons':Counter(),'inputs':Counter(),'timings':{}})
                if action:
                    stats['actions'][action.get('kind','unknown')]+=1
                    if action.get('kind')=='wait':stats['wait_reasons'][action.get('reason','unknown')]+=1
                    timing={'analysis_ms':row.get('analysis_ms'),**row.get('timing_diagnostics',{})}
                    for key,value in timing.items():
                        if key.endswith('_ms') and isinstance(value,(int,float)):
                            stats['timings'].setdefault(key,[]).append(value)
                elif row.get('kind') and ('input_started' in row or row.get('followup')):
                    stats['inputs'][row['kind']]+=1

    def offer_frame(self, path, frame):
        if self.closed:return
        name=Path(path).name
        if name.startswith('final'):
            self.save_final(path,frame)
            return
        priority = 2 if '-stall' in name else 1 if ('diagnostic-' in name or 'transition-' in name) else 0
        now=time.monotonic()
        if not priority and now-self.last_regular<2:
            self.dropped['sampled_frames']+=1;return
        if not priority:self.last_regular=now
        rel=self.relative(path)
        try:self.jobs.put_nowait((rel,frame,priority,now))
        except queue.Full:
            self.dropped['image_queue_full']+=1
            if priority:
                try:self.jobs.get_nowait();self.jobs.task_done()
                except queue.Empty:pass
                try:self.jobs.put_nowait((rel,frame,priority,now))
                except queue.Full:pass

    def encode(self):
        lower_thread_priority()
        import cv2
        while True:
            item=self.jobs.get()
            try:
                if item is None or self._stop_event.is_set():return
                name,frame,priority,captured_at=item
                original=[frame.shape[1],frame.shape[0]]
                ratio=min(1,1536/max(original))
                if ratio<1:frame=cv2.resize(frame,None,fx=ratio,fy=ratio,interpolation=cv2.INTER_LINEAR)
                for quality in (82,70,55):
                    ok,data=encode_jpeg(frame, quality)
                    if not ok:raise ValueError('JPEG encoder unavailable')
                    if len(data)<=MAX_IMAGE_BYTES:break
                if len(data)>MAX_IMAGE_BYTES:
                    frame=cv2.resize(frame,None,fx=.65,fy=.65,interpolation=cv2.INTER_LINEAR)
                    ok,data=encode_jpeg(frame, 65)
                if not ok or len(data)>MAX_IMAGE_BYTES:
                    self.dropped['oversized_images']+=1;continue
                with self.lock:
                    if name in self.images:self.image_size-=len(self.images.pop(name)[0])
                    self.images[name]=(data.tobytes(),{'original_size':original,'stored_size':[frame.shape[1],frame.shape[0]],'priority':priority})
                    self.image_size+=len(data)
                    self.media_order.pop(name,None);self.media_order[name]=captured_at
                    self.trim_images()
            except Exception as error:
                self.details['image_error']=self.scrub(str(error));self.dropped['image_errors']+=1
            finally:self.jobs.task_done()

    def save_final(self,path,frame):
        import cv2
        original=[frame.shape[1],frame.shape[0]]
        ratio=min(1,1536/max(original))
        if ratio<1:frame=cv2.resize(frame,None,fx=ratio,fy=ratio,interpolation=cv2.INTER_LINEAR)
        ok,data=encode_jpeg(frame, 92)
        if not ok:raise RuntimeError('Final result screenshot encoding failed')
        name=self.relative(path)
        saved='round-screenshots/'+normalize_jpeg_arcname(name)
        file=self.root/saved
        write_bytes(file, data.tobytes())
        with self.lock:
            old=self.final_images.get(name)
            if old:self.image_size-=old['bytes']
            self.final_images[name]={'file':saved,'original_size':original,
                'stored_size':[frame.shape[1],frame.shape[0]],'priority':2,
                'retention':'capacity-limited','bytes':len(data),
                'sha256':hashlib.sha256(data).hexdigest()}
            self.image_size+=len(data)
            self.media_order.pop(name,None);self.media_order[name]=time.monotonic()
            self.trim_images()

    def _image_priority(self, name):
        if name in self.final_images:
            return self.final_images[name].get('priority', 2)
        if name in self.images:
            return self.images[name][1].get('priority', 0)
        return 0

    def remove_image(self,name):
        self.media_order.pop(name,None)
        if name in self.final_images:
            info=self.final_images.pop(name)
            self.image_size-=info['bytes']
            (self.root/info['file']).unlink(missing_ok=True)
            self.dropped['old_final_images']+=1
        elif name in self.images:
            self.image_size-=len(self.images.pop(name)[0])
        self.dropped['old_images']+=1

    def trim_images(self):
        while self.image_size>IMAGE_BYTES or len(self.media_order)>100:
            victim=min(self.media_order,key=lambda name:(self._image_priority(name),self.media_order[name]))
            self.remove_image(victim)

    def save_round(self,directory,report):
        import statistics
        game=Path(directory).name
        with self.lock:
            stats=self.game_stats.pop(game,{'actions':{},'wait_reasons':{},'inputs':{},'timings':{}})
            if report.get('inference'):
                self.details.update(device=report['inference']['backend'],inference=report['inference'])
            timings={key:{'count':len(values),'median_ms':statistics.median(values),
                          'mean_ms':statistics.mean(values),'total_ms':sum(values),'max_ms':max(values)}
                     for key,values in stats['timings'].items() if values}
            final=self.final_images.get(self.relative(Path(directory)/'final.jpg'))
            row=self.scrub({'schema_version':1,'round':self.round_count+1,'game_id':game,
                           'model':self.details.get('model'),'recorded_at':time.time(),**report,
                           'actions':dict(stats['actions']),'wait_reasons':dict(stats['wait_reasons']),
                           'actual_inputs':dict(stats['inputs']),'timings':timings,
                           'final_screenshot':final})
            self.round_file.write(json.dumps(row,ensure_ascii=False,separators=(',',':')).encode('utf8')+b'\n')
            self.round_file.flush()
            self.round_count+=1
        return row

    def _cleanup_staged_files(self):
        for name in ('trace.jsonl', 'inputs.jsonl', 'round-results.jsonl', 'model-check.json', 'result-check.json'):
            (self.root / name).unlink(missing_ok=True)
        for folder in ('round-screenshots', 'runs'):
            target = self.root / folder
            if target.is_dir():
                shutil.rmtree(target, ignore_errors=True)

    def finish(self, error=None, *, worker_timeout=10.0):
        if self.closed:return self.archives[0] if self.archives else None
        with self.lock:
            self.closed=True
            self.trace_file.close();self.event_file.close();self.round_file.close()
        worker_stopped = stop_worker_queue(self.jobs, self.thread, worker_timeout, self._stop_event)
        self.root.mkdir(parents=True,exist_ok=True)
        with self.lock:
            if not worker_stopped:
                self.dropped['worker_timeout'] += 1
                self.details['worker_timeout'] = True
            if error:self.details['exception']=error
            self.details.update(ended_at=time.time(),mode='compact',archive_target_bytes=MAX_ARCHIVE_BYTES,
                                log_retention='critical inputs and round results kept in full; trace.jsonl bounded head+tail only if text exceeds 25 MB',
                                round_retention='all result text; screenshots evict routine frames before anomaly and final frames',
                                final_screenshot_retention='capacity-limited; protected ahead of routine frames',
                                archive_hard_limit_bytes=MAX_ARCHIVE_BYTES,
                                overflow_policy='single bounded ZIP capped at 25 MB',
                                final_screenshots=len(self.final_images),
                                rounds_recorded=self.round_count,
                                screenshots='sampled game frames plus stall/anomaly/final evidence; no full video',
                                dropped=dict(self.dropped),actions=dict(self.counts),wait_reasons=dict(self.waits),
                                per_food=self.labels)
            for name in (*self.images, *self.final_images):
                self.media_order.setdefault(name, 0)
            final_images = dict(self.final_images)
            images = dict(self.images)
            media_order = dict(self.media_order)
            dropped_base = Counter(self.dropped)
            details_base = dict(self.details)

        entries = [
            ArchiveEntry('inputs.jsonl', self.root / 'inputs.jsonl', tier=0, trimmable_text=False),
            ArchiveEntry('round-results.jsonl', self.root / 'round-results.jsonl', tier=0, trimmable_text=False),
            ArchiveEntry('trace.jsonl', self.root / 'trace.jsonl', tier=0, trimmable_text=True),
        ]
        metadata_budget=1_000_000
        for path in sorted(self.root.rglob('*.json')):
            if path.name not in ('summary.json','version.json','capture-profile.json','model-check.json','result-check.json'):continue
            if path.stat().st_size>min(metadata_budget,128_000):continue
            try:data=json.dumps(self.scrub(json.loads(path.read_text(encoding='utf8'))),ensure_ascii=False,indent=2).encode('utf8')
            except (ValueError,OSError):continue
            entries.append(ArchiveEntry('metadata/'+self.relative(path), data, tier=0, compressible=True))
            metadata_budget-=len(data)
        log=self.root/'launcher.log'
        if log.exists():
            with log.open('rb') as stream:
                stream.seek(max(0,log.stat().st_size-128_000))
                tail = self.scrub(stream.read().decode('utf8','replace')).encode('utf8')
            entries.append(ArchiveEntry('launcher-tail.txt', tail, tier=0, compressible=True))

        arcname_to_key = {}
        key_to_arcname = {}
        for name, info in final_images.items():
            arc = info['file']
            arcname_to_key[arc] = name
            key_to_arcname[name] = arc
            order = float(media_order.get(name, 0.0)) + 1e6
            entries.append(ArchiveEntry(arc, self.root / arc, tier=1, order=order, compressible=False))
        for name, (data, info) in images.items():
            arc = 'screenshots/' + normalize_jpeg_arcname(name)
            arcname_to_key[arc] = name
            key_to_arcname[name] = arc
            prio = info.get('priority', 0)
            tier = 1 if prio >= 1 else 2
            order = float(media_order.get(name, 0.0)) + (5e5 if prio >= 2 else 0.0)
            entries.append(ArchiveEntry(arc, data, tier=tier, order=order, compressible=False))

        staged_target = staging_archive_path(self.root, 'cooking')
        output = staged_target or (self.root / ('CollectCooking-' + self.root.name + '.zip'))

        def finalize_manifest(kept, evicted, truncated):
            kept_set = set(kept)
            evicted_finals = sum(1 for arc in evicted if arcname_to_key.get(arc) in final_images)
            dropped_snapshot = Counter(dropped_base)
            if evicted:
                dropped_snapshot['old_images'] += len(evicted)
            if evicted_finals:
                dropped_snapshot['old_final_images'] += evicted_finals
            index = {}
            for name, info in final_images.items():
                if info['file'] in kept_set:
                    index[name] = dict(info)
            for name, (_data, info) in images.items():
                arc = key_to_arcname[name]
                if arc in kept_set:
                    index[name] = {'file': arc, **info}
            details_snapshot = dict(
                details_base,
                dropped=dict(dropped_snapshot),
                final_screenshots=sum(1 for name in final_images if final_images[name]['file'] in kept_set),
                truncated_text=truncated,
            )
            return [
                ArchiveEntry('image-index.json', json.dumps(index, ensure_ascii=False, indent=2).encode('utf8'), tier=0, compressible=True),
                ArchiveEntry('diagnostic.json', json.dumps(self.scrub(details_snapshot), ensure_ascii=False, indent=2).encode('utf8'), tier=0, compressible=True),
            ]

        result = build_bounded_diagnostic_zip(
            output,
            entries,
            limit=MAX_ARCHIVE_BYTES,
            compresslevel=1,
            finalize_manifest=finalize_manifest,
        )

        with self.lock:
            for arc in result.evicted:
                key = arcname_to_key.get(arc)
                if key is not None:
                    self.remove_image(key)
            self.details['dropped'] = dict(self.dropped)
            self.details['final_screenshots'] = len(self.final_images)
            self.details['truncated_text'] = result.truncated_text
            self.archives = [output]

        if staged_target is not None:
            self._cleanup_staged_files()
            prune_old_archives(output.parent, mode='cooking')
            if not any(self.root.iterdir()):
                cleanup_staging_dir(self.root)
        return output
