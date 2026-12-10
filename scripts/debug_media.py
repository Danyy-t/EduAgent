from pathlib import Path
import os,shutil,subprocess,json,sys
from eduagent.inventory import inventory_paths
from eduagent.extractors.media import MediaExtractor
def main(path):
 p=Path(path).resolve();ff=os.environ.get('EDUAGENT_FFMPEG') or shutil.which('ffmpeg');fp=os.environ.get('EDUAGENT_FFPROBE') or shutil.which('ffprobe')
 print(json.dumps({'file':str(p),'exists':p.is_file(),'size':p.stat().st_size if p.exists() else None,'ffmpeg':ff,'ffprobe':fp},ensure_ascii=False,indent=2))
 if not p.is_file():return 2
 if not ff or not fp:return 3
 probe=subprocess.run([fp,'-v','error','-show_streams','-show_format','-of','json',str(p)],capture_output=True,text=True,encoding='utf-8',errors='replace')
 print('FFPROBE',probe.returncode,probe.stderr[-2000:]);
 try: print(json.dumps(json.loads(probe.stdout),ensure_ascii=False,indent=2))
 except Exception as e: print('INVALID JSON',repr(e),probe.stdout[:2000])
 source=inventory_paths([p])[0][0];result=MediaExtractor().extract(source,p,p.parent/'debug-output',{'ffmpeg_path':ff,'ffprobe_path':fp,'timeout_seconds':120,'video_profile':'fast','max_video_frames':10,'video_frame_interval_seconds':1,'audio_segment_seconds':5,'audio_segment_overlap_seconds':1})
 print(result.model_dump_json(indent=2));return 0 if result.status=='success' else 1
if __name__=='__main__':sys.exit(main(sys.argv[1] if len(sys.argv)>1 else 'tests/fixtures/media/with_audio.mp4'))
