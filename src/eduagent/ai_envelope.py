from __future__ import annotations
from pathlib import Path
import json,hashlib
from .ai_models import MaterialEnvelope,SourceRef,ArtifactRef

def build_envelopes(materials_path:Path,extraction_path:Path,inventory_path:Path|None=None)->list[MaterialEnvelope]:
 materials=json.loads(Path(materials_path).read_text(encoding='utf-8'));extraction=json.loads(Path(extraction_path).read_text(encoding='utf-8'))
 inventory={}
 if inventory_path and Path(inventory_path).exists():
  raw=json.loads(Path(inventory_path).read_text(encoding='utf-8'));inventory={x['source_id']:x for x in raw.get('files',[])}
 runs={x.get('source_id'):x for x in extraction.get('results',[])};envelopes=[]
 for m in materials:
  ids=list(m.get('source_file_ids',[]));sources=[];blocks=[];tables=[];artifacts=[];errors=[];warnings=[];texts=[];statuses=[]
  for sid in ids:
   ref=next((x for x in m.get('provenance',{}).get('members',[]) if x.get('source_id')==sid),{})
   inv=inventory.get(sid,{})
   sources.append(SourceRef(source_id=sid,uri=inv.get('uri') or ref.get('uri'),sha256=inv.get('sha256') or ref.get('sha256'),size_bytes=inv.get('size_bytes'),filename=Path(inv.get('uri','')).name or None))
   def collect(node):
    if not node:return
    statuses.append(node.get('status','partial'));errors.extend(node.get('errors',[]));warnings.extend(node.get('warnings',[]))
    if node.get('text'):texts.append(node['text'])
    for b in node.get('blocks',[]):blocks.append({'source_id':node.get('source_id'),**b})
    for t in node.get('tables',[]):tables.append({'source_id':node.get('source_id'),**t})
    for a in node.get('media_files',[]):
     kind=a.get('artifact_type') or a.get('type') or 'binary';aid=a.get('artifact_id') or hashlib.sha256(f"{a.get('sha256')}:{a.get('path')}".encode()).hexdigest()[:20]
     artifacts.append(ArtifactRef(artifact_id=aid,artifact_type=kind,source_id=node.get('source_id') or sid,parent_id=a.get('parent_id') or node.get('parent_id'),root_id=a.get('root_id') or sid,path=a['path'],sha256=a.get('sha256'),size_bytes=a.get('size_bytes') or a.get('bytes'),start_time_seconds=a.get('start_time_seconds') or a.get('origin',{}).get('timestamp_seconds'),end_time_seconds=a.get('end_time_seconds'),requires_analysis=a.get('requires_analysis',True),status=a.get('status','success'),provenance=a.get('origin',{})))
    for child in node.get('children',[]):collect(child)
   collect(runs.get(sid))
  status='failed' if statuses and all(x=='failed' for x in statuses) else ('partial' if any(x in {'failed','partial','unavailable'} for x in statuses) else 'success')
  env=MaterialEnvelope(material_id=m['material_id'],title=m['title'],grouping_mode=m['grouping_mode'],source_ids=ids,source_files=sources,text='\n'.join(texts),blocks=blocks,tables=tables,artifacts=artifacts,
   images=[a for a in artifacts if a.artifact_type in {'image','image_page','embedded_image'}],
   video_frames=[a for a in artifacts if a.artifact_type=='video_frame'],
   audio_segments=[a for a in artifacts if a.artifact_type=='audio_segment'],
   subtitles=[a for a in artifacts if 'subtitle' in a.artifact_type.lower()],
   requires_analysis=[a.artifact_id for a in artifacts if a.requires_analysis],processing_status=status,errors=errors,warnings=warnings,provenance=m.get('provenance',{}))
  validate_envelope(env);envelopes.append(env)
 return envelopes

def validate_envelope(env:MaterialEnvelope):
 ids=set(env.source_ids)
 if ids!={s.source_id for s in env.source_files}:raise ValueError('source_ids and source_files are inconsistent')
 for a in env.artifacts:
  if a.source_id not in ids and a.root_id not in ids and a.parent_id not in ids:
   # Nested source ids are valid when a root id anchors the artifact in this material.
   if a.root_id not in ids:raise ValueError(f'orphan artifact {a.artifact_id}')
  if not Path(a.path).exists():raise ValueError(f'missing artifact path: {a.path}')
