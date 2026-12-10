from pathlib import Path
import os,shutil,hashlib,subprocess
import pytest
from eduagent.inventory import inventory_paths
from eduagent.extractors.media import MediaExtractor
FX=Path(__file__).parent/'fixtures'/'media'
FF=Path(os.environ.get('EDUAGENT_FFMPEG') or shutil.which('ffmpeg') or '')
FP=Path(os.environ.get('EDUAGENT_FFPROBE') or shutil.which('ffprobe') or '')
pytestmark=pytest.mark.skipif(not FF.is_file() or not FP.is_file(),reason='FFmpeg/FFprobe unavailable')
def run(path,out,**opts):
 src=inventory_paths([path])[0][0];return MediaExtractor().extract(src,path,out,{'ffmpeg_path':str(FF),'ffprobe_path':str(FP),'video_profile':'fast','video_frame_interval_seconds':1,'max_video_frames':10,'audio_segment_seconds':5,'audio_segment_overlap_seconds':1,'timeout_seconds':60,**opts})
def test_video_frames_audio_stream_cache_artifacts(tmp_path):
 r=run(FX/'with_audio.mp4',tmp_path);assert r.status=='success',r.errors;assert r.metadata['duration_seconds']>=7 and r.metadata['video_coverage']['frames_extracted']<=10
 assert any(x['artifact_type']=='video_frame' for x in r.media_files) and any(x['artifact_type']=='audio_segment' for x in r.media_files)
 for x in r.media_files: assert Path(x['path']).exists() and hashlib.sha256(Path(x['path']).read_bytes()).hexdigest()==x['sha256']
def test_silent_video_and_audio_segmentation(tmp_path):
 r=run(FX/'silent.mp4',tmp_path);assert r.status=='success',r.errors;assert not any(x['codec_type']=='audio' for x in r.metadata['streams'])
 a=run(FX/'long.wav',tmp_path);assert a.status=='success',a.errors;segs=[x for x in a.media_files if x['artifact_type']=='audio_segment'];assert len(segs)>2 and segs[1]['start_time_seconds']<segs[0]['end_time_seconds']
def test_corrupt_media(tmp_path):
 r=run(FX/'corrupt.mp4',tmp_path);assert r.status=='failed' and r.errors
