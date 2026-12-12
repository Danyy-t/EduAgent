"""Bounded recursive extraction of source attachments and archive members.

Generated frames and normalized/segmented audio are terminal artifacts; only original
embedded media and extracted archive members are considered child inputs.
"""
from __future__ import annotations
from pathlib import Path
import hashlib, mimetypes
from eduagent.inventory import inventory_paths
from .archive import safe_extract_zip
from .registry import ExtractorRegistry

RECURSIVE_EXTRACTION_VERSION="recursive-extraction-v3"

class RecursiveExtractionError(RuntimeError): pass

class RecursiveExtractor:
    def __init__(self, output_dir: Path, options: dict | None = None):
        self.output=Path(output_dir);self.options=options or {};self.registry=ExtractorRegistry()
        self.max_depth=int(self.options.get('max_nesting_depth',5));self.max_objects=int(self.options.get('max_nested_objects',500))
        self.max_bytes=int(self.options.get('max_extracted_total_bytes',1_000_000_000));self.max_item=int(self.options.get('max_embedded_object_bytes',100_000_000))
        self.seen=set();self.objects=0;self.total=0;self.edges=[]

    @staticmethod
    def _sha(path):
        h=hashlib.sha256()
        with Path(path).open('rb') as f:
            for block in iter(lambda:f.read(1024*1024),b''):h.update(block)
        return h.hexdigest()

    def process(self, source, depth=0, root_id=None, parent_id=None, origin=None):
        root_id=root_id or source.source_id;path=source.local_path
        if depth>self.max_depth:return {'source_id':source.source_id,'status':'partial','errors':['maximum nesting depth reached']}
        digest=source.sha256
        if digest in self.seen:
            self.edges.append({'root_id':root_id,'parent_id':parent_id,'child_id':source.source_id,'sha256':digest,'origin':origin,'deduplicated':True})
            return {'source_id':source.source_id,'status':'cached','duplicate_content':True}
        self.seen.add(digest);self.objects+=1;self.total+=source.size_bytes
        if self.objects>self.max_objects or source.size_bytes>self.max_item or self.total>self.max_bytes:
            return {'source_id':source.source_id,'status':'partial','errors':['global recursive extraction limit exceeded']}
        self.edges.append({'root_id':root_id,'parent_id':parent_id,'child_id':source.source_id,'artifact_type':'source_object','depth':depth,'sha256':digest,'size_bytes':source.size_bytes,'path':str(path),'origin':origin or source.origin,'status':'processing'})
        if path.suffix.lower()=='.zip':
            try: members=safe_extract_zip(path,self.output/'nested-archives'/source.source_id,max_bytes=self.max_bytes,max_files=max(1,self.max_objects-self.objects+1),max_depth=self.max_depth)
            except Exception as exc:return {'source_id':source.source_id,'root_id':root_id,'parent_id':parent_id,'depth':depth,'status':'partial','extractor':'zip','errors':[f'{type(exc).__name__}: {exc}']}
            results=[]
            for member in members:
                try:
                    child=inventory_paths([member])[0][0]
                    results.append(self.process(child,depth+1,root_id,source.source_id,{'archive_path':str(member.relative_to(self.output/'nested-archives'/source.source_id))}))
                except Exception as exc: results.append({'status':'partial','errors':[f'{type(exc).__name__}: {exc}'],'path':str(member)})
            return {'source_id':source.source_id,'root_id':root_id,'parent_id':parent_id,'depth':depth,'status':'success','extractor':'zip','children':results}
        handler=self.registry.select(path,source.media_type)
        if not handler:return {'source_id':source.source_id,'status':'partial','warnings':['unsupported embedded format']}
        result=handler.extract(source,path,self.output/'artifacts'/source.source_id,self.options).model_dump(mode='json')
        children=[]
        retained=[]
        for artifact in result.get('media_files',[]):
            artifact_path=Path(artifact.get('path',''))
            try: size=artifact_path.stat().st_size
            except OSError: retained.append(artifact);continue
            if size>self.max_item or self.total+size>self.max_bytes or self.objects>=self.max_objects:
                artifact_path.unlink(missing_ok=True);result.setdefault('warnings',[]).append('global recursive artifact limit reached; remaining extraction is partial');result['status']='partial'
                continue
            self.total+=size;self.objects+=1;retained.append(artifact)
            artifact.update({'root_id':root_id,'parent_id':source.source_id,'depth':depth+1,'source_path':str(path)})
        result['media_files']=retained
        for item in result.get('media_files',[]):
            # Only original embedded binaries are inputs; rendered images/frames/audio chunks are terminal.
            child_type=item.get('artifact_type') or item.get('type')
            if child_type not in {'mp4','mov','avi','mkv','webm','wav','mp3','m4a','aac','flac','ogg','image','png','jpg','jpeg'}:continue
            child_path=Path(item.get('path',''))
            if not child_path.is_file():continue
            info=child_path.stat()
            if info.st_size>self.max_item or self.total+info.st_size>self.max_bytes:
                result.setdefault('warnings',[]).append('recursive artifact byte limit reached');result['status']='partial';continue
            child_hash=self._sha(child_path)
            child={'source_id':child_hash[:20],'uri':child_path.resolve().as_uri(),'local_path':child_path,'filename':child_path.name,'media_type':mimetypes.guess_type(child_path.name)[0] or 'application/octet-stream','size_bytes':info.st_size,'sha256':child_hash,'origin':{'parent_id':source.source_id,**item.get('origin',{})}}
            from eduagent.models import SourceFile
            child_source=SourceFile.model_validate(child)
            children.append(self.process(child_source,depth+1,root_id,source.source_id,item.get('origin')))
        result['children']=children;result['root_id']=root_id;result['parent_id']=parent_id;result['depth']=depth
        return result
