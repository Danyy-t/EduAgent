from pathlib import Path
import hashlib,json,shutil,subprocess
from eduagent.models import ExtractedContent,SourceFile
from .base import Extractor

PROFILES={'fast':(60,30),'balanced':(15,120),'detailed':(5,500)}
def sha(path):
 h=hashlib.sha256()
 with path.open('rb') as f:
  for b in iter(lambda:f.read(1024*1024),b''): h.update(b)
 return h.hexdigest()

class MediaExtractor(Extractor):
 version='3'
 IMAGE={'.png','.jpg','.jpeg','.webp','.bmp','.tif','.tiff','.gif'}
 AUDIO={'.mp3','.wav','.ogg','.m4a','.flac','.aac'}
 VIDEO={'.mp4','.avi','.mkv','.mov','.webm','.mpeg','.mpg','.m4v'}
 def supports(self,ext,mime): return ext in self.IMAGE|self.AUDIO|self.VIDEO
 def extract(self,s,p,out,options):
  ext=p.suffix.lower();out=Path(out);out.mkdir(parents=True,exist_ok=True)
  if ext in self.IMAGE:
   try:
    from PIL import Image,ImageOps
    im=Image.open(p);meta={'width':im.width,'height':im.height,'format':im.format,'mode':im.mode,'frames':getattr(im,'n_frames',1)}
    dest=out/f'{s.source_id}-normalized.png';ImageOps.exif_transpose(im).convert('RGB').save(dest)
    return ExtractedContent(source_id=s.source_id,metadata=meta,media_files=[self._artifact(s,p,dest,'normalized_image')],warnings=['OCR/visual interpretation not run; image requires analysis'],extractor='pillow',provenance=[{'source_id':s.source_id,'uri':s.uri}])
   except Exception as e:return ExtractedContent(source_id=s.source_id,status='failed',errors=[str(e)],extractor='pillow')
  ffmpeg=str(options.get('ffmpeg_path') or shutil.which('ffmpeg') or '')
  ffprobe=str(options.get('ffprobe_path') or shutil.which('ffprobe') or '')
  if not Path(ffmpeg).is_file() or not Path(ffprobe).is_file():return ExtractedContent(source_id=s.source_id,status='failed',errors=['FFmpeg/FFprobe unavailable; configure extraction.ffmpeg_path and ffprobe_path or PATH'],extractor='ffmpeg')
  timeout=int(options.get('timeout_seconds',120));limit_bytes=int(options.get('max_extracted_total_bytes',1_000_000_000));items=[];warnings=[]
  stage='ffprobe'
  def run(args,tool=None):
   nonlocal stage
   stage=tool or ('ffprobe' if args[0]==ffprobe else 'ffmpeg')
   return subprocess.run(args,capture_output=True,text=True,encoding='utf-8',errors='replace',timeout=timeout,check=True)
  def add(dest,typ,stream=None,start=None,end=None):
   if dest.stat().st_size>int(options.get('max_embedded_object_bytes',100_000_000)):dest.unlink(missing_ok=True);raise ValueError('artifact size limit exceeded')
   if sum(Path(x['path']).stat().st_size for x in items)+dest.stat().st_size>limit_bytes:dest.unlink(missing_ok=True);raise ValueError('total artifact size limit exceeded')
   a={'artifact_id':hashlib.sha256((s.source_id+str(dest)).encode()).hexdigest()[:20],'parent_id':s.source_id,'artifact_type':typ,'source_path':str(p),'stream_index':stream,'start_time_seconds':start,'end_time_seconds':end,'sha256':sha(dest),'size_bytes':dest.stat().st_size,'path':str(dest),'requires_analysis':True,'status':'success','origin':{'source_id':s.source_id,'uri':s.uri}}
   items.append(a);return a
  try:
   probe=json.loads(run([ffprobe,'-v','error','-show_streams','-show_format','-of','json',str(p)],'ffprobe').stdout)
   streams=probe.get('streams',[]);fmt=probe.get('format',{});duration=float(fmt.get('duration') or max((float(x.get('duration',0)) for x in streams),default=0))
   meta={'duration_seconds':duration,'format':fmt,'streams':streams,'stream_summary':[{'index':x.get('index'),'type':x.get('codec_type'),'codec':x.get('codec_name'),'width':x.get('width'),'height':x.get('height'),'fps':x.get('r_frame_rate'),'channels':x.get('channels'),'sample_rate':x.get('sample_rate'),'language':x.get('tags',{}).get('language')} for x in streams]}
   if ext in self.AUDIO:
    self._audio(p,s,out,options,ffmpeg,streams,duration,timeout,add)
   else:
    profile=options.get('video_profile','balanced');step,limit=PROFILES.get(profile,PROFILES['balanced']);step=float(options.get('video_frame_interval_seconds',step));limit=min(limit,int(options.get('max_video_frames',limit)))
    vstream=next((x for x in streams if x.get('codec_type')=='video'),None)
    if not vstream:raise ValueError('video stream missing')
    if duration>0:
     count=min(limit,max(1,int(duration//step)+1));last=max(0.0,duration-min(0.5,step/2));times=sorted(set([i*last/(count-1) for i in range(count)] if count>1 else [0]))
     for i,ts in enumerate(times):
      dest=out/f'{s.source_id}-frame-{i:04d}.jpg';run([ffmpeg,'-y','-threads','1','-ss',str(ts),'-i',str(p),'-map',f'0:{vstream["index"]}','-frames:v','1','-q:v','3','-threads','1',str(dest)]);add(dest,'video_frame',vstream['index'],ts,ts)
    # Extract each selected audio stream to PCM WAV; report all other streams.
    audio=[x for x in streams if x.get('codec_type')=='audio'];selected=audio
    langs=options.get('audio_stream_languages',[])
    if options.get('audio_stream_selection')=='language':selected=[x for x in audio if x.get('tags',{}).get('language') in langs]
    if audio and not selected:warnings.append('Audio streams exist but none matched requested languages')
    for st in selected:self._audio(p,s,out,options,ffmpeg,[st],duration,timeout,add,stream_index=st['index'])
    if options.get('video_scene_detection') and duration:
     try:
      scene=run([ffmpeg,'-i',str(p),'-vf',"select='gt(scene,0.35)',showinfo",'-an','-f','null','NUL'])
      warnings.append('Scene detection enabled; inspect FFmpeg diagnostic log for scene timestamps')
     except subprocess.CalledProcessError as e:warnings.append('Scene detection unavailable: '+(e.stderr or '')[-300:])
    subs=[x for x in streams if x.get('codec_type')=='subtitle']
    for st in subs:
     if st.get('codec_name') in {'subrip','ass','ssa','webvtt','text'}:
      dest=out/f'{s.source_id}-subtitle-{st["index"]}.srt'
      try:run([ffmpeg,'-y','-i',str(p),'-map',f'0:{st["index"]}',str(dest)]);add(dest,'subtitle',st['index'])
      except Exception as e:warnings.append(f'Subtitle stream {st["index"]} extraction failed: {e}')
     else:warnings.append(f'Unsupported subtitle codec {st.get("codec_name")} on stream {st["index"]}')
    meta['video_coverage']={'profile':profile,'sampling_interval_seconds':step,'max_frames':limit,'frames_extracted':sum(x['artifact_type']=='video_frame' for x in items),'duration_seconds':duration,'coverage':'sampled, not full semantic analysis'}
   return ExtractedContent(source_id=s.source_id,metadata=meta,media_files=items,warnings=warnings,extractor='ffmpeg',provenance=[{'source_id':s.source_id,'uri':s.uri}])
  except Exception as e:
   detail={'stage':stage,'tool':ffprobe if stage=='ffprobe' else ffmpeg,'returncode':getattr(e,'returncode',None),'exception':type(e).__name__,'description':str(e),'stderr':getattr(e,'stderr','')[-2000:] if getattr(e,'stderr',None) else ''}
   return ExtractedContent(source_id=s.source_id,status='failed',errors=[json.dumps(detail,ensure_ascii=False)],extractor='ffmpeg')
 @staticmethod
 def _artifact(s,p,dest,typ):return {'artifact_id':hashlib.sha256((s.source_id+str(dest)).encode()).hexdigest()[:20],'parent_id':s.source_id,'artifact_type':typ,'source_path':str(p),'sha256':sha(dest),'size_bytes':dest.stat().st_size,'path':str(dest),'requires_analysis':True,'status':'success','origin':{'source_id':s.source_id,'uri':s.uri}}
 @staticmethod
 def _audio(p,s,out,options,ffmpeg,streams,duration,timeout,add,stream_index=None):
  seg=float(options.get('audio_segment_seconds',600));overlap=float(options.get('audio_segment_overlap_seconds',0));step=max(.01,seg-overlap)
  for st in streams:
   index=st.get('index',stream_index);start=0.;part=0
   while start<max(duration,.01):
    end=min(start+seg,duration);dest=out/f'{s.source_id}-audio-{index}-{part:04d}.wav'
    subprocess.run([ffmpeg,'-y','-ss',str(start),'-i',str(p),'-map',f'0:{index}','-t',str(max(.01,end-start)),'-vn','-ac','1','-ar','16000','-c:a','pcm_s16le',str(dest)],capture_output=True,timeout=timeout,check=True)
    add(dest,'audio_segment',index,start,end);start+=step;part+=1
