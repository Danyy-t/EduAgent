from pathlib import Path
import csv,json,hashlib
from eduagent.models import LearningMaterial,SourceFile
def group_files(files:list[SourceFile],mode='file',*,depth=1,manifest:Path|None=None,pattern='{stem}'):
    groups={}
    if mode=='manifest':
        raw=json.loads(manifest.read_text(encoding='utf-8')) if manifest.suffix.lower()=='.json' else list(csv.DictReader(manifest.open(encoding='utf-8-sig',newline='')))
        for row in raw:
            key=str(row.get('material_id') or row.get('group') or row.get('title'))
            ids=set(str(row.get('files','')).split(';'))
            matched=[f for f in files if f.source_id in ids or f.filename in ids or f.uri in ids]
            missing=ids-{f.source_id for f in matched}-{f.filename for f in matched}-{f.uri for f in matched}
            groups[key]=(matched,{'rule':'explicit manifest membership','missing_entries':sorted(x for x in missing if x)})
    else:
        for f in files:
            p=f.local_path
            key=(f.source_id if mode=='file' else str(Path(*p.parts[-(depth+1):-1])) if mode=='folder' and p else pattern.format(stem=p.stem if p else f.filename, parent=p.parent.name if p else '', name=f.filename) if mode=='filename' else p.parent.name if p else f.filename)
            if key not in groups: groups[key]=([],{'rule':mode,'depth':depth if mode=='folder' else None})
            groups[key][0].append(f)
    result=[]
    for key,(items,explanation) in groups.items():
        if not items: continue
        mid=hashlib.sha256(key.encode()).hexdigest()[:20]
        result.append(LearningMaterial(material_id=mid,title=key,grouping_mode=mode,source_file_ids=[x.source_id for x in items],provenance={'uris':[x.uri for x in items],'grouping_explanation':explanation,'members':[{'source_id':x.source_id,'uri':x.uri,'sha256':x.sha256} for x in items]}))
    return result
