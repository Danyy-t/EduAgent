from pathlib import Path
import os,subprocess,shutil
ROOT=Path(__file__).resolve().parents[1]/'tests'/'fixtures'/'media'
def build():
 ROOT.mkdir(parents=True,exist_ok=True); ff=os.environ.get('EDUAGENT_FFMPEG') or shutil.which('ffmpeg')
 if not ff: raise SystemExit('Set EDUAGENT_FFMPEG or install FFmpeg')
 def run(name,args): subprocess.run([ff,'-y',*args,str(ROOT/name)],check=True,timeout=90,capture_output=True)
 lav='sine=frequency=440:duration=8'; run('with_audio.mp4',['-f','lavfi','-i','testsrc2=size=320x240:rate=10:duration=8','-f','lavfi','-i',lav,'-c:v','libx264','-c:a','aac','-shortest'])
 run('silent.mp4',['-f','lavfi','-i','testsrc2=size=320x240:rate=10:duration=8','-c:v','libx264'])
 run('scenes.mp4',['-f','lavfi','-i','color=red:size=320x240:duration=3','-f','lavfi','-i','color=blue:size=320x240:duration=3','-filter_complex','[0:v][1:v]concat=n=2:v=1:a=0','-c:v','libx264'])
 run('subtitled.mp4',['-f','lavfi','-i','testsrc=size=320x240:duration=4','-f','lavfi','-i','sine=duration=4','-f','lavfi','-i','color=black:s=320x240:d=4','-map','0:v','-map','1:a','-map','2:v','-c:v:0','libx264','-c:a','aac','-c:v:1','libx264','-metadata:s:v:1','title=subtitle-placeholder'])
 run('audio.wav',['-f','lavfi','-i','sine=frequency=500:duration=13','-ar','44100'])
 run('long.wav',['-f','lavfi','-i','sine=frequency=330:duration=13','-ar','44100'])
 (ROOT/'corrupt.mp4').write_bytes(b'broken media')
if __name__=='__main__':build()
