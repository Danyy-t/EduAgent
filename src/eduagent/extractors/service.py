from pathlib import Path
from concurrent.futures import ThreadPoolExecutor,as_completed
import hashlib,json
from threading import Lock
from eduagent.inventory import inventory_paths
from .registry import ExtractorRegistry
class ExtractionService:
    def __init__(self,cache_dir:Path,output_dir:Path,*,cache_enabled=True,parallelism=2,options=None):
        self.cache_dir,self.output_dir=cache_dir,output_dir;self.cache_enabled=cache_enabled;self.parallelism=parallelism;self.options=options or {};self.registry=ExtractorRegistry();self._cache_locks={};self._cache_locks_guard=Lock()
    def run(self,roots,force=False,exclude_paths=None):
        files,scan_errors=inventory_paths(roots,exclude_paths=exclude_paths);results=[];errors=list(scan_errors)
        def one(src):
            p=src.local_path;handler=self.registry.select(p,src.media_type)
            if self.options.get('recursive_extraction',False):
                from .recursive import RecursiveExtractor,RECURSIVE_EXTRACTION_VERSION
                version=getattr(handler,'version','zip-1') if handler else 'unsupported-1'
                key=hashlib.sha256(json.dumps({'sha256':src.sha256,'extractor':version,
                    'recursive_version':RECURSIVE_EXTRACTION_VERSION,'options':self.options,'schema':3},
                    sort_keys=True,default=str).encode()).hexdigest()
                cache=self.cache_dir/'recursive'/f'{key}.json'
                with self._cache_locks_guard: lock=self._cache_locks.setdefault(key,Lock())
                with lock:
                    return self._recursive_cached(src,handler,key,cache,force)
            if p.suffix.lower()=='.zip':
                from .archive import safe_extract_zip
                extracted=safe_extract_zip(p,self.output_dir/'archives'/src.source_id,max_bytes=self.options.get('archive_max_bytes',500_000_000),max_files=self.options.get('archive_max_files',5000))
                return {'source_id':src.source_id,'archive_files':[str(x) for x in extracted],'status':'success','extractor':'zip'}
            if not handler:return {'source_id':src.source_id,'status':'partial','warnings':['unsupported format'],'extractor':None}
            key=hashlib.sha256(f'{src.sha256}:{handler.name}:{handler.version}:{json.dumps(self.options,sort_keys=True)}'.encode()).hexdigest(); cache=self.cache_dir/(key+'.json')
            if self.cache_enabled and not force and cache.exists(): return json.loads(cache.read_text(encoding='utf-8'))|{'status':'cached'}
            result=handler.extract(src,p,self.output_dir,self.options).model_dump(mode='json');result['cache_key']=key
            if self.cache_enabled:cache.parent.mkdir(parents=True,exist_ok=True);cache.write_text(json.dumps(result,ensure_ascii=False),encoding='utf-8')
            return result

        with ThreadPoolExecutor(max_workers=self.parallelism) as pool:
            future_map={pool.submit(one,f):f for f in files}
            for fut in as_completed(future_map):
                try:results.append(fut.result())
                except Exception as e: errors.append({'path':str(future_map[fut].local_path),'error':f'{type(e).__name__}: {e}'})
        return {'files_seen':len(files),'results':results,'errors':errors}

    def _recursive_cached(self,src,handler,key,cache,force):
        from .recursive import RecursiveExtractor
        miss_reason='cache_not_found'
        if self.cache_enabled and not force and cache.is_file():
            try:
                cached=json.loads(cache.read_text(encoding='utf-8'))
                if cached.get('cache_schema')!=3: miss_reason='schema_mismatch'
                elif cached.get('status')!='success': miss_reason='invalid_result_status'
                else:
                    validation=self._artifacts_valid(cached)
                    if validation is None:
                        self._rebind(cached,src.source_id,None,src.uri)
                        cached['cache_status']='hit';cached.pop('cache_miss_reason',None);return cached
                    miss_reason=validation
            except json.JSONDecodeError: miss_reason='deserialization_error'
            except OSError: miss_reason='cache_read_error'
            except (TypeError,ValueError) as exc: miss_reason=f'cache_rebind_error: {exc}'
        elif not self.cache_enabled: miss_reason='cache_disabled'
        elif force: miss_reason='forced_refresh'
        result=RecursiveExtractor(self.output_dir,self.options).process(src)
        result['cache_key']=key;result['cache_status']='miss';result['cache_miss_reason']=miss_reason
        if self.cache_enabled and result.get('status')=='success' and self._artifacts_valid(result) is None:
            cache.parent.mkdir(parents=True,exist_ok=True);temp=cache.with_suffix('.tmp')
            result['cache_schema']=3
            temp.write_text(json.dumps(result,ensure_ascii=False),encoding='utf-8');temp.replace(cache)
        return result

    @classmethod
    def _artifacts_valid(cls,node):
        for item in node.get('media_files',[]):
            path=Path(item.get('path',''))
            if not path.is_file():return 'artifact_missing'
            h=hashlib.sha256()
            with path.open('rb') as f:
                for block in iter(lambda:f.read(1024*1024),b''):h.update(block)
            if h.hexdigest()!=item.get('sha256'):return 'artifact_hash_mismatch'
        for child in node.get('children',[]):
            error=cls._artifacts_valid(child)
            if error:return error
        return None

    @staticmethod
    def _rebind(node,root_id,parent_id,source_uri=None):
        node['root_id']=root_id;node['parent_id']=parent_id
        if source_uri:
            node['source_id']=root_id
            node['provenance']=[{'source_id':root_id,'uri':source_uri}]
        for item in node.get('media_files',[]):item['root_id']=root_id;item['parent_id']=node.get('source_id')
        for child in node.get('children',[]):ExtractionService._rebind(child,root_id,node.get('source_id'))
