import os
import shutil
import subprocess
import re
import tempfile
from typing import Optional
from dotenv import load_dotenv
from fastapi import FastAPI, UploadFile, File
from openai import OpenAI
from PIL import Image
import yt_dlp
import whisper

load_dotenv()

client = OpenAI(api_key=os.getenv("OPENAI_API_KEY"))

app = FastAPI()

os.makedirs("storage", exist_ok=True)
os.makedirs("storage/clips", exist_ok=True)

FONT_PATH = "/Library/Fonts/Arial Unicode.ttf"


def escape_text(text: str) -> str:
    if not text:
        return ""
    text = text.replace("\\", "\\\\")
    text = text.replace("'", "\u2019")
    text = text.replace(":", "\\:")
    text = text.replace("%", "\\%")
    return text


def format_time(seconds) -> str:
    ms = int(round(float(seconds) * 1000))
    h = ms // 3_600_000
    ms %= 3_600_000
    m = ms // 60_000
    ms %= 60_000
    s = ms // 1000
    ms %= 1000
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def generate_srt(segments, output_file: str):
    lines = []
    for idx, seg in enumerate(segments, start=1):
        start = format_time(seg.get("start", 0.0))
        end = format_time(seg.get("end", 0.0))
        text = (seg.get("text") or "").strip()
        if not text:
            continue
        lines.append(str(idx))
        lines.append(f"{start} --> {end}")
        lines.append(text)
        lines.append("")
    os.makedirs(os.path.dirname(output_file), exist_ok=True)
    with open(output_file, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))


def parse_highlights(text: str):
    pattern = r"시작시간:\s*(.+?)\n끝시간:\s*(.+?)(?:\n|$)"
    matches = re.findall(pattern, text)
    return [(s.strip(), e.strip()) for s, e in matches if s.strip() and e.strip()]


def generate_video_text(transcript: str):
    prompt = f"""
너는 KPOP 쇼츠 전문 카피라이터다.
아래 자막을 읽고 유튜브 쇼츠 영상에 들어갈 텍스트를 만들어라.

조건
- MZ 스타일, 짧고 강하게, 클릭 유도, 감정 자극

출력 형식 (반드시 이 형식으로만 출력)
MAIN: (메인 문구)
SUB: (서브 문구)

자막:
{transcript[:2000]}
"""
    response = client.chat.completions.create(
        model="gpt-4o-mini",
        messages=[{"role": "user", "content": prompt}],
    )
    content = response.choices[0].message.content or ""
    main_match = re.search(r"MAIN\s*:\s*(.+)", content, re.IGNORECASE)
    sub_match = re.search(r"SUB\s*:\s*(.+)", content, re.IGNORECASE)
    main = main_match.group(1).strip() if main_match else "놓치면 후회"
    sub = sub_match.group(1).strip() if sub_match else "지금 바로 확인"
    return main, sub


def make_white_bg(path: str, width=1080, height=1920):
    img = Image.new("RGB", (width, height), color=(255, 255, 255))
    img.save(path)


def cut_video(
    input_file: str,
    start: str,
    end: str,
    template_index: int,
    main_text: str,
    sub_text: str,
    song_title: str,
    artist: str,
    release_date: str,
    output_file: str,
):
    os.makedirs(os.path.dirname(output_file), exist_ok=True)

    m = escape_text(main_text or "")
    s = escape_text(sub_text or "")
    song = escape_text(song_title or "")
    art = escape_text(artist or "")
    rel = escape_text(release_date or "")
    font = FONT_PATH

    bg_path = tempfile.mktemp(suffix=".png")
    clip_path = tempfile.mktemp(suffix=".mp4")

    try:
        # 1단계: 구간 자르기
        cut_cmd = [
            "ffmpeg", "-y",
            "-ss", str(start),
            "-to", str(end),
            "-i", input_file,
            "-c:v", "libx264", "-preset", "fast", "-crf", "20",
            "-c:a", "aac", "-b:a", "192k",
            clip_path,
        ]
        subprocess.run(cut_cmd, capture_output=True)

        # 2단계: 템플릿별 합성
        if template_index in (0, 1, 3):
            make_white_bg(bg_path)

            if template_index == 0:
                # 상단 흰색 + 영상 세로 꽉 (y=430)
                vid_w, vid_h, vid_y = 1080, 1490, 430
                tc = "white"
                border = ":borderw=4:bordercolor=black"
                mx, my = "(w-text_w)/2", 180
                sx, sy = "(w-text_w)/2", 290
                songx, songy = "90", 520
                artx, arty = "90", 585
                relx, rely = "90", 640

            elif template_index == 1:
                # 상단 흰색(텍스트) + 중간 16:9 영상(y=430) + 하단 흰색(곡정보)
                vid_w, vid_h, vid_y = 1080, 607, 430
                tc = "black"
                border = ""
                mx, my = "(w-text_w)/2", 150
                sx, sy = "(w-text_w)/2", 255
                songx, songy = "(w-text_w)/2", 1110
                artx, arty = "(w-text_w)/2", 1165
                relx, rely = "(w-text_w)/2", 1215

            else:  # 3
                # 상단 흰색(텍스트) + 중간 큰 영상(y=500) + 하단 흰색(곡정보)
                vid_w, vid_h, vid_y = 1080, 1030, 500
                tc = "black"
                border = ""
                mx, my = "(w-text_w)/2", 160
                sx, sy = "(w-text_w)/2", 265
                songx, songy = "(w-text_w)/2", 1590
                artx, arty = "(w-text_w)/2", 1645
                relx, rely = "(w-text_w)/2", 1695

            txt = (
                f"drawtext=fontfile='{font}':text='{m}':fontcolor={tc}:fontsize=70:x={mx}:y={my}{border},"
                f"drawtext=fontfile='{font}':text='{s}':fontcolor={tc}:fontsize=45:x={sx}:y={sy}{border},"
                f"drawtext=fontfile='{font}':text='{song}':fontcolor={tc}:fontsize=38:x={songx}:y={songy},"
                f"drawtext=fontfile='{font}':text='{art}':fontcolor={tc}:fontsize=33:x={artx}:y={arty}"
            )
            if rel:
                txt += f",drawtext=fontfile='{font}':text='{rel}':fontcolor={tc}:fontsize=28:x={relx}:y={rely}"

            compose_cmd = [
                "ffmpeg", "-y",
                "-loop", "1", "-i", bg_path,
                "-i", clip_path,
                "-filter_complex",
                f"[1:v]scale={vid_w}:{vid_h}[vid];[0:v][vid]overlay=x=0:y={vid_y}[bg2];[bg2]{txt}[outv]",
                "-map", "[outv]",
                "-map", "1:a?",
                "-c:v", "libx264", "-preset", "fast", "-crf", "20",
                "-c:a", "aac", "-b:a", "192k",
                "-shortest",
                output_file,
            ]

        else:
            # 풀스크린 (템플릿 2, 4)
            tc = "white"
            border = ":borderw=4:bordercolor=black"
            border2 = ":borderw=2:bordercolor=black"

            if template_index == 2:
                mx, my = "80", 160
                sx, sy = "80", 265
            else:  # 4
                mx, my = "(w-text_w)/2", 160
                sx, sy = "(w-text_w)/2", 265

            songx, songy = "(w-text_w)/2", 1750
            artx, arty = "(w-text_w)/2", 1805
            relx, rely = "(w-text_w)/2", 1855

            txt = (
                f"scale=1080:1920:force_original_aspect_ratio=cover,crop=1080:1920,"
                f"drawtext=fontfile='{font}':text='{m}':fontcolor={tc}:fontsize=70:x={mx}:y={my}{border},"
                f"drawtext=fontfile='{font}':text='{s}':fontcolor={tc}:fontsize=45:x={sx}:y={sy}{border},"
                f"drawtext=fontfile='{font}':text='{song}':fontcolor={tc}:fontsize=38:x={songx}:y={songy}{border2},"
                f"drawtext=fontfile='{font}':text='{art}':fontcolor={tc}:fontsize=33:x={artx}:y={arty}{border2}"
            )
            if rel:
                txt += f",drawtext=fontfile='{font}':text='{rel}':fontcolor={tc}:fontsize=28:x={relx}:y={rely}{border2}"

            compose_cmd = [
                "ffmpeg", "-y",
                "-i", clip_path,
                "-vf", txt,
                "-map", "0:v", "-map", "0:a?",
                "-c:v", "libx264", "-preset", "fast", "-crf", "20",
                "-c:a", "aac", "-b:a", "192k",
                output_file,
            ]

        result = subprocess.run(compose_cmd, capture_output=True, text=True)
        if result.returncode != 0:
            print(f"[FFmpeg 에러] 템플릿 {template_index}:\n{result.stderr[-800:]}")

    finally:
        for p in [bg_path, clip_path]:
            if os.path.exists(p):
                os.remove(p)


@app.get("/")
def home():
    return {"message": "AI Contents Platform Running"}


@app.post("/upload")
async def upload_video(file: UploadFile = File(...)):
    file_path = f"storage/{file.filename}"
    with open(file_path, "wb") as buffer:
        shutil.copyfileobj(file.file, buffer)
    return {"filename": file.filename, "path": file_path}


@app.get("/download")
def download_video(url: str):
    ydl_opts = {
        "outtmpl": "storage/%(title)s.%(ext)s",
        "format": "best",
        "noplaylist": True,
    }
    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        ydl.download([url])
    return {"status": "download complete"}


@app.post("/process-video")
def process_video(
    url: str,
    song_title: str = "곡 제목",
    artist: str = "아티스트",
    release_date: str = "",
):
    # 1. 유튜브 다운로드
    ydl_opts = {
        "outtmpl": "storage/%(title)s.%(ext)s",
        "format": "best",
        "noplaylist": True,
        "quiet": True,
    }
    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(url, download=True)
        filename = ydl.prepare_filename(info)

    # 2. Whisper 자막 생성
    model = whisper.load_model("base")
    result = model.transcribe(filename)
    transcript = result["text"]
    segments = result.get("segments", [])

    # 3. SRT 저장
    srt_path = "storage/subtitles.srt"
    if segments:
        generate_srt(segments, srt_path)

    # 4. 메인/서브 워딩 자동 생성
    main_text, sub_text = generate_video_text(transcript)

    # 5. GPT 하이라이트 추출
    prompt = f"""
다음 자막에서 유튜브 쇼츠로 사용할 하이라이트 구간 5개를 찾아라.

조건
- 각 구간 반드시 50~59초
- 시청자가 끝까지 보게 만드는 부분
- 가장 임팩트 있는 부분
- 후킹 요소가 처음부터 강한 부분

자막:
{transcript}

결과 형식
1.
시작시간:
끝시간:

2.
시작시간:
끝시간:

3.
시작시간:
끝시간:

4.
시작시간:
끝시간:

5.
시작시간:
끝시간:
"""
    response = client.chat.completions.create(
        model="gpt-4o-mini",
        messages=[{"role": "user", "content": prompt}],
    )
    highlight_text = response.choices[0].message.content
    highlights = parse_highlights(highlight_text)

    # 6. 쇼츠 5개 생성
    clips = []
    for i, (start, end) in enumerate(highlights[:5]):
        output_path = f"storage/clips/short_{i}.mp4"
        cut_video(
            input_file=filename,
            start=start,
            end=end,
            template_index=i,
            main_text=main_text,
            sub_text=sub_text,
            song_title=song_title,
            artist=artist,
            release_date=release_date,
            output_file=output_path,
        )
        clips.append(output_path)

    return {
        "video": filename,
        "main_text": main_text,
        "sub_text": sub_text,
        "highlights": highlight_text,
        "clips": clips,
    }


@app.post("/generate-hook")
def generate_hook(text: str, style: str):
    prompt = f"""
너는 조회수를 터뜨리는 KPOP 쇼츠 카피라이터다.
카테고리별로 후킹 문구를 만들어라.

카테고리: 충격형 3개 / 감정형 3개 / 입덕형 3개 / 팬덤형 3개 / 궁금증형 3개

핵심 규칙: MZ 스타일, 직설적, 궁금증 유발, 15~30자

좋은 예시
요즘 폼 제일 미친 거 같은 가수..걍 찢어버림
들으면 무조건 첫사랑 생각난다는 노래
이 무대 하나로 분위기 뒤집힘

스타일: {style}
자막: {text}

출력 형식
충격형 1. 2. 3.
감정형 1. 2. 3.
입덕형 1. 2. 3.
팬덤형 1. 2. 3.
궁금증형 1. 2. 3.
"""
    response = client.chat.completions.create(
        model="gpt-4o-mini",
        messages=[{"role": "user", "content": prompt}],
    )
    return {"hooks": response.choices[0].message.content}