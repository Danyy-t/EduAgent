"""Create local synthetic multimodal materials; optional speech uses an installed Windows voice."""
from __future__ import annotations

import json
import hashlib
import os
import shutil
import subprocess
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT=Path(__file__).resolve().parents[1]
OUT=ROOT/"tests"/"fixtures"/"multimodal"
OUT.mkdir(parents=True,exist_ok=True)
RUSSIAN_SENTENCE=("Машинное обучение — это раздел искусственного интеллекта, который позволяет компьютерам "
                  "находить закономерности в данных. Обучение с учителем использует размеченные данные. "
                  "Обучение без учителя позволяет обнаруживать скрытые структуры в данных. "
                  "Линейная регрессия применяется для прогнозирования числовых значений")
ENGLISH_SENTENCE="A linear model maps features to a numeric output."


def font(size:int):
    for candidate in ("C:/Windows/Fonts/arial.ttf","C:/Windows/Fonts/segoeui.ttf","arial.ttf"):
        try:return ImageFont.truetype(candidate,size)
        except OSError:pass
    return ImageFont.load_default()


def create_images():
    bilingual=Image.new("RGB",(1200,650),"white");draw=ImageDraw.Draw(bilingual)
    draw.text((50,50),"Учебный материал / Study material",font=font(46),fill="black")
    draw.text((55,150),RUSSIAN_SENTENCE,font=font(37),fill="black")
    draw.text((55,230),ENGLISH_SENTENCE,font=font(37),fill="black")
    bilingual.save(OUT/"bilingual_text.png")

    scan=Image.new("RGB",(1275,1650),"white");d=ImageDraw.Draw(scan)
    d.rectangle((55,50,1220,1600),outline="#555555",width=3)
    d.text((110,110),"ЛИНЕЙНАЯ МОДЕЛЬ",font=font(64),fill="black")
    d.text((110,260),"Модель прогнозирует значение y по входному признаку x.",font=font(37),fill="#222222")
    d.text((110,340),"Формула: y = a x + b",font=font(42),fill="black")
    d.text((110,450),"Пример: при x = 2, a = 3 и b = 1 получаем y = 7.",font=font(34),fill="#222222")
    scan.save(OUT/"scanned_lesson.png")

    graph=Image.new("RGB",(1200,800),"white");g=ImageDraw.Draw(graph)
    g.line((130,680,1080,680),fill="black",width=6);g.line((130,680,130,100),fill="black",width=6)
    for x,label in ((250,"1"),(430,"2"),(610,"3"),(790,"4"),(970,"5")):
        g.line((x,670,x,690),fill="black",width=3);g.text((x-8,705),label,font=font(28),fill="black")
    for y,label in ((570,"2"),(460,"4"),(350,"6"),(240,"8"),(130,"10")):
        g.line((120,y,140,y),fill="black",width=3);g.text((70,y-16),label,font=font(25),fill="black")
    g.line((220,590,1000,160),fill="#1565c0",width=10)
    g.text((405,30),"Зависимость y от x",font=font(42),fill="black")
    g.text((1060,705),"x",font=font(31),fill="black");g.text((72,87),"y",font=font(31),fill="black")
    graph.save(OUT/"labeled_graph.png")

    diagram=Image.new("RGB",(1200,600),"white");q=ImageDraw.Draw(diagram)
    boxes=[(55,210,320,390,"Признаки x"),(465,210,735,390,"Модель f(x)"),(880,210,1140,390,"Прогноз y")]
    for left,top,right,bottom,label in boxes:
        q.rounded_rectangle((left,top,right,bottom),radius=18,outline="#174a7e",width=7,fill="#eaf3fb")
        bound=q.textbbox((0,0),label,font=font(38));w=bound[2]-bound[0]
        q.text((left+(right-left-w)/2,top+65),label,font=font(38),fill="#111111")
    q.line((330,300,450,300),fill="#222222",width=8);q.polygon([(450,285),(475,300),(450,315)],fill="#222222")
    q.line((745,300,865,300),fill="#222222",width=8);q.polygon([(865,285),(890,300),(865,315)],fill="#222222")
    diagram.save(OUT/"learning_diagram.png")
    return bilingual,scan,graph,diagram


def create_speech()->Path|None:
    supplied=os.getenv("EDUAGENT_TEST_SPEECH_WAV")
    if supplied and Path(supplied).is_file():
        source=Path(supplied).resolve();destination=(OUT/"known_russian_speech.wav").resolve()
        if source!=destination:shutil.copy2(source,destination)
        return destination
    powershell=shutil.which("powershell") or shutil.which("pwsh")
    if not powershell:return None
    wav=OUT/"known_russian_speech.wav";script=OUT/"_sapi_tts.ps1"
    escaped=str(wav).replace("'","''");sentence=RUSSIAN_SENTENCE.replace("'","''")
    script.write_text("\n".join([
        "Add-Type -AssemblyName System.Speech",
        "$synth = New-Object System.Speech.Synthesis.SpeechSynthesizer",
        "$voice = $synth.GetInstalledVoices() | Where-Object { $_.VoiceInfo.Culture.Name -like 'ru*' } | Select-Object -First 1",
        "if (-not $voice) { exit 3 }",
        "$synth.SelectVoice($voice.VoiceInfo.Name)",
        f"$synth.SetOutputToWaveFile('{escaped}')",
        f"$synth.Speak('{sentence}')",
        "$synth.Dispose()",
    ]),encoding="utf-8")
    try:
        result=subprocess.run([powershell,"-NoProfile","-ExecutionPolicy","Bypass","-File",str(script)],
            capture_output=True,timeout=60,check=False)
        if result.returncode==0 and wav.is_file() and wav.stat().st_size>1000:return wav
    except (OSError,subprocess.TimeoutExpired):pass
    finally:script.unlink(missing_ok=True)
    wav.unlink(missing_ok=True);return None


def create_documents(images):
    import fitz
    from docx import Document
    bilingual,scan,graph,diagram=images
    pdf=fitz.open()
    page=pdf.new_page(width=612,height=792)
    page.insert_text((55,70),"Linear models: features and numeric predictions",fontsize=19)
    page.insert_text((55,110),"A linear model estimates y from x.",fontsize=13)
    image_path=OUT/"labeled_graph.png";page.insert_image(fitz.Rect(55,150,555,500),filename=str(image_path))
    scan_pdf=fitz.open();p=scan_pdf.new_page(width=612,height=792);p.insert_image(p.rect,filename=str(OUT/"scanned_lesson.png"))
    scan_pdf.save(OUT/"scanned_page.pdf");scan_pdf.close()
    pdf.new_page(width=612,height=792).insert_image(fitz.Rect(35,35,577,752),filename=str(OUT/"learning_diagram.png"))
    pdf.save(OUT/"lesson_with_graph_and_diagram.pdf");pdf.close()

    doc=Document();doc.add_heading("Линейная модель",0)
    doc.add_paragraph(RUSSIAN_SENTENCE)
    table=doc.add_table(rows=2,cols=2);table.cell(0,0).text="Признак";table.cell(0,1).text="Результат"
    table.cell(1,0).text="2";table.cell(1,1).text="7"
    doc.add_picture(str(OUT/"learning_diagram.png"),width=__import__('docx').shared.Inches(5.5))
    doc.add_paragraph("Подпись: признаки поступают в модель, которая вычисляет прогноз.")
    doc.save(OUT/"lesson_with_embedded_image.docx")


def create_video(image_path:Path,audio_path:Path|None):
    ffmpeg=os.getenv("EDUAGENT_FFMPEG") or shutil.which("ffmpeg")
    if not ffmpeg:return "FFmpeg unavailable; video fixture was not created."
    output=OUT/"lesson_video.mp4"
    command=[ffmpeg,"-y","-loop","1","-framerate","1","-i",str(image_path)]
    if audio_path:command.extend(["-i",str(audio_path)])
    command.extend(["-c:v","libx264","-pix_fmt","yuv420p","-t",str(8 if audio_path else 4),"-r","1"])
    if audio_path:command.extend(["-c:a","aac","-shortest"])
    command.append(str(output))
    completed=subprocess.run(command,capture_output=True,timeout=120,check=False)
    return str(output) if completed.returncode==0 else "FFmpeg could not create video: "+completed.stderr.decode("utf-8","replace")[-500:]


def main():
    images=create_images();audio=create_speech();create_documents(images)
    video=create_video(OUT/"learning_diagram.png",audio)
    expected={"known_russian_phrase":RUSSIAN_SENTENCE,"known_english_text_in_image":ENGLISH_SENTENCE,
              "audio_reference_available":bool(audio),"audio_file":str(audio) if audio else None,
              "audio_sha256":hashlib.sha256(audio.read_bytes()).hexdigest() if audio else None,"video":video}
    (OUT/"ground_truth.json").write_text(json.dumps(expected,ensure_ascii=False,indent=2),encoding="utf-8")
    if not audio:
        (OUT/"recording_instructions_ru.txt").write_text(
            "Запишите фразу: «"+RUSSIAN_SENTENCE+"»\n"
            "Сохраните WAV: data/host_acceptance/known_russian_speech.wav относительно корня EduAgent.\n"
            "Говорите обычным темпом в тихом помещении, без музыки; сохраните PCM WAV, mono или stereo, 16 kHz либо выше.\n"
            "После записи задайте $env:EDUAGENT_TEST_SPEECH_WAV = (Resolve-Path .\\data\\host_acceptance\\known_russian_speech.wav).Path и повторно запустите этот скрипт.\n"
            "Скрипт копирует WAV в tests/fixtures/multimodal для инвентаризации, а ground_truth.json получает реальный SHA-256 записи.\n",
            encoding="utf-8")
    print(json.dumps({"output":str(OUT),"audio_created":bool(audio),"video":video},ensure_ascii=False,indent=2))


if __name__=="__main__":main()
