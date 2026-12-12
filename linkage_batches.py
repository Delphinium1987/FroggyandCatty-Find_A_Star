"""Coalesce short visual reviews into a single native-scale 4×4 sheet."""

import json
import time
import uuid
from concurrent.futures import Future
from contextlib import closing
from dataclasses import dataclass, field
from threading import Condition

import link_db
import review
import store


@dataclass(eq=False)
class Entry:
    folder: object
    epochs: list
    unavailable: list
    signature: str
    single: object
    future: Future = field(default_factory=Future)
    queued: float = field(default_factory=time.monotonic)


class VisualBatcher:
    def __init__(self, traffic, dwell=.75):
        self.traffic = traffic
        self.dwell = dwell
        self.queue = []
        self.changed = Condition()

    @staticmethod
    def cached(gid, signature):
        if not (store.DATA/"linkages.sqlite3").is_file():
            return None
        with closing(link_db.connect()) as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='link_visual_votes'").fetchone():
                return None
            row = db.execute("SELECT decision FROM link_visual_votes WHERE gid=? AND signature=?",
                             (gid,signature)).fetchone()
        return json.loads(row[0]) if row else None

    def submit(self, folder, epochs, unavailable, signature, single):
        if len(epochs)>=16:
            return single()
        entry = Entry(folder,epochs,unavailable,signature,single)
        group = []
        with self.changed:
            self.queue.append(entry)
            self.changed.notify_all()
            while entry in self.queue:
                if self.queue[0] is not entry:
                    self.changed.wait()
                    continue
                cells = 0
                for job in self.queue:
                    if cells+len(job.epochs)>16:
                        break
                    cells += len(job.epochs)
                    group.append(job)
                delay = entry.queued+self.dwell-time.monotonic()
                if cells==16 or len(group)<len(self.queue) or delay<=0:
                    del self.queue[:len(group)]
                    self.changed.notify_all()
                    break
                group.clear()
                self.changed.wait(delay)
        if group:
            try:
                answers = [single()] if len(group)==1 else self._combined(group)
            except BaseException as exc:
                for job in group:
                    job.future.set_exception(exc)
            else:
                for job,answer in zip(group,answers):
                    job.future.set_result(answer)
        return entry.future.result()

    def _combined(self, group):
        from linkage_evidence import render_triptych_sheet, _validate
        call = uuid.uuid4().hex
        folder = store.DATA/"linkages"/".matrices"/call
        epochs = [epoch for job in group for epoch in job.epochs]
        paths,cells = render_triptych_sheet(folder,epochs,origins=[j.folder for j in group for _ in j.epochs])
        roster = []
        offset = 0
        for index,job in enumerate(group,1):
            members = cells[offset:offset+len(job.epochs)]
            for epoch,cell in enumerate(members,1):
                cell['epoch'] = epoch
            roster.append(dict(group=index,linkage_id=job.folder.name,cells=members,unavailable=job.unavailable))
            offset += len(members)
        store.atomic_json(folder/"cells.json",roster)
        schema = store.read_json(store.ROOT/"linkage-review-schema.json")
        schema['required'].append('group')
        schema['properties']['group'] = {'type':'integer'}
        store.atomic_json(folder/"schema.json",{'type':'object','additionalProperties':False,'required':['results'],
                'properties':{'results':{'type':'array','items':schema}}})
        prompt = ("Independent asteroid tracklets share this 4x4 page. A cell is a native-resolution Warp, Stack, "
                  "approximate Diff triptych. Group numbers identify DIFFERENT objects. Within EACH group return its "
                  "own epoch votes numbered from 1, whole-track verdict and Chinese reasons. Only vote on supplied "
                  "cells; predictions are not measurements. Never use another group's nights as confirmation. "
                  "Coordinates use a top-left origin. "+json.dumps(roster))
        def request(telemetry):
            raw = review.invoke_images(paths,prompt,folder/"schema.json",review.MODEL,telemetry=telemetry)
            replies = raw.get("results",[])
            by_group = {r.get("group"):r for r in replies}
            if len(replies)!=len(group) or set(by_group)!=set(range(1,len(group)+1)):
                raise ValueError("Sol response is missing a linkage or has a duplicate group")
            return [_validate(by_group[i],job.epochs) for i,job in enumerate(group,1)]
        answers = self.traffic.run(request)
        stamp = store.now()
        with closing(link_db.connect()) as db,db:
            db.execute("""CREATE TABLE IF NOT EXISTS link_visual_votes(gid TEXT,signature TEXT,
                       decision TEXT NOT NULL,PRIMARY KEY(gid,signature))""")
            for i,(job,answer) in enumerate(zip(group,answers),1):
                answer.update(model=review.MODEL,reasoning_effort=review.REASONING_EFFORT,call_id=call,
                              at=stamp,batch_group=i,matrix_path=f".matrices/{call}/sheet-1.png")
                db.execute("INSERT OR REPLACE INTO link_visual_votes VALUES(?,?,?)",
                           (job.folder.name,job.signature,link_db.encode(answer)))
        return answers
