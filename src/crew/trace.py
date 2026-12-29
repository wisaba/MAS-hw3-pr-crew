import json, time, datetime, uuid
from pathlib import Path

class Trace:
    def __init__(self, path):
        self.path=Path(path); self.path.parent.mkdir(parents=True,exist_ok=True)
        self.run_id=self.path.parent.name; self.counter=0
    def emit(self, kind, **data):
        self.counter+=1
        row={'event_id':self.counter,'run_id':self.run_id,'time_utc':datetime.datetime.now(datetime.timezone.utc).isoformat(),'kind':kind,**data}
        with self.path.open('a',encoding='utf-8') as f: f.write(json.dumps(row,ensure_ascii=False)+'\n')
        return row
