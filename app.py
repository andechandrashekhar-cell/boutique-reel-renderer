import os
import re
import time
import uuid
import shutil
import subprocess
import requests
from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel
from PIL import Image, ImageDraw, ImageFont

app = FastAPI()

RENDER_SECRET = os.environ.get("RENDER_API_SECRET", "")
OUTPUT_DIR = "/tmp/renders"
os.makedirs(OUTPUT_DIR, exist_ok=True)

class RenderRequest(BaseModel):
    boutique_name: str = "Pair2Style"
    location_line: str = "Kukatpally, Hyderabad"
    hook_cloth_url: str
    look1_url: str
    look2_url: str = ""
    hook_caption: str = ""
    caption_line1: str = ""
    caption_line2: str = ""
    audio_url: str = ""

def cleanup_old_renders(max_age_sec: int = 900):
    now = time.time()
    try:
        for fname in os.listdir(OUTPUT_DIR):
            fpath = os.path.join(OUTPUT_DIR, fname)
            if os.path.isfile(fpath) and (now - os.path.getmtime(fpath)) > max_age_sec:
                os.remove(fpath)
    except Exception:
        pass

def normalize_drive_url(url: str) -> str:
    if not url:
        return ""
    drive_host = "drive" + ".google.com"
    m = re.search(r"/d/([a-zA-Z0-9_-]{20,})", url)
    if m:
        return f"https://{drive_host}/uc?export=download&id={m.group(1)}"
    m2 = re.search(r"[?&]id=([a-zA-Z0-9_-]{20,})", url)
    if m2 and drive_host in url:
        return f"https://{drive_host}/uc?export=download&id={m2.group(1)}"
    return url

def download_file(url: str, dest_path: str) -> bool:
    if not url:
        return False
    clean_url = normalize_drive_url(url.strip())
    try:
        session = requests.Session()
        r = session.get(clean_url, timeout=45, allow_redirects=True)
        if (
            r.status_code == 200
            and len(r.content) > 500
            and not r.content[:15].lower().startswith(b"<!doctype html")
        ):
            with open(dest_path, "wb") as f:
                f.write(r.content)
            return True
    except Exception:
        pass
    return False

def load_font(paths, size):
    for p in paths:
        if os.path.exists(p):
            try:
                return ImageFont.truetype(p, size)
            except Exception:
                pass
    return ImageFont.load_default()

def resolve_caption_font_and_text(caption: str):
    has_telugu = bool(re.search(r"[\u0C00-\u0C7F]", caption))
    has_hindi = bool(re.search(r"[\u0900-\u097F]", caption))
    has_tamil = bool(re.search(r"[\u0B80-\u0BFF]", caption))
    has_kannada = bool(re.search(r"[\u0C80-\u0CFF]", caption))

    if has_telugu:
        font = load_font([
            "/usr/share/fonts/truetype/noto/NotoSansTelugu-Bold.ttf",
            "/usr/share/fonts/truetype/noto/NotoSansTelugu-Regular.ttf"
        ], 36)
        clean = caption.replace("&", " • ")
        clean = re.sub(r"[A-Za-z]+", "", clean)
        clean = re.sub(r"\s{2,}", " ", clean).strip()
        return font, clean

    if has_hindi:
        font = load_font([
            "/usr/share/fonts/truetype/noto/NotoSansDevanagari-Bold.ttf",
            "/usr/share/fonts/truetype/noto/NotoSansDevanagari-Regular.ttf"
        ], 36)
        clean = caption.replace("&", " • ")
        clean = re.sub(r"[A-Za-z]+", "", clean)
        clean = re.sub(r"\s{2,}", " ", clean).strip()
        return font, clean

    if has_tamil:
        font = load_font([
            "/usr/share/fonts/truetype/noto/NotoSansTamil-Bold.ttf",
            "/usr/share/fonts/truetype/noto/NotoSansTamil-Regular.ttf"
        ], 34)
        clean = caption.replace("&", " • ")
        clean = re.sub(r"[A-Za-z]+", "", clean)
        clean = re.sub(r"\s{2,}", " ", clean).strip()
        return font, clean

    if has_kannada:
        font = load_font([
            "/usr/share/fonts/truetype/noto/NotoSansKannada-Bold.ttf",
            "/usr/share/fonts/truetype/noto/NotoSansKannada-Regular.ttf"
        ], 34)
        clean = caption.replace("&", " • ")
        clean = re.sub(r"[A-Za-z]+", "", clean)
        clean = re.sub(r"\s{2,}", " ", clean).strip()
        return font, clean

    font = load_font([
        "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
    ], 35)
    return font, caption.strip()

def wrap_caption_lines(text: str, max_chars: int = 38) -> str:
    words = text.split()
    lines = []
    cur = ""
    for w in words:
        test = (cur + " " + w).strip()
        if len(test) <= max_chars:
            cur = test
        else:
            if cur:
                lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return "\n".join(lines[:2])

def make_framed_slide(img_path: str, out_path: str, brand: str, location: str, caption: str, is_hook: bool):
    W, H = 1080, 1920
    canvas = Image.new("RGBA", (W, H), (12, 10, 9, 255))

    src = Image.open(img_path).convert("RGBA")
    if is_hook:
        vp_h = 1580
        scale = max(W / src.width, vp_h / src.height)
        nw, nh = int(src.width * scale), int(src.height * scale)
        resized = src.resize((nw, nh), Image.LANCZOS)
        left = (nw - W) // 2
        top = (nh - vp_h) // 2
        cropped = resized.crop((left, top, left + W, top + vp_h))
        canvas.paste(cropped, (0, 175))
    else:
        vp_h = 1365
        scale = min(W / src.width, vp_h / src.height)
        nw, nh = int(src.width * scale), int(src.height * scale)
        resized = src.resize((nw, nh), Image.LANCZOS)
        x_off = (W - nw) // 2
        y_off = 175 + (vp_h - nh) // 2
        canvas.paste(resized, (x_off, y_off))

    src.close()
    draw = ImageDraw.Draw(canvas)

    serif_bold = load_font([
        "/usr/share/fonts/truetype/noto/NotoSerif-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSerif-Bold.ttf"
    ], 52)
    serif_sub = load_font([
        "/usr/share/fonts/truetype/noto/NotoSerif-Regular.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSerif.ttf"
    ], 24)
    footer_sub = load_font([
        "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
    ], 24)

    # Top Header Bar (0..175)
    draw.rectangle([(0, 0), (W, 175)], fill=(12, 10, 9, 255))
    draw.line([(0, 174), (W, 174)], fill=(212, 175, 55, 255), width=3)
    draw.text((W // 2, 68), brand.upper(), font=serif_bold, fill=(245, 230, 200, 255), anchor="mm")
    draw.text((W // 2, 128), "BESPOKE COUTURE STUDIO", font=serif_sub, fill=(212, 175, 55, 255), anchor="mm")

    # Slide 1 Cloth-Feature Hook Card OR Slides 2 & 3 Dedicated Lower-Third Band
    if is_hook:
        if caption:
            caption_font, clean_caption = resolve_caption_font_and_text(caption)
            display_text = wrap_caption_lines(clean_caption, 38)
            draw.rounded_rectangle([(50, 1475), (1030, 1685)], radius=24, fill=(15, 12, 10, 235), outline=(212, 175, 55, 255), width=3)
            draw.multiline_text((W // 2, 1580), display_text, font=caption_font, fill=(255, 246, 218, 255), anchor="mm", align="center", spacing=12)
        else:
            draw.rounded_rectangle([(200, 1480), (880, 1570)], radius=45, fill=(15, 12, 10, 230), outline=(212, 175, 55, 255), width=3)
            draw.text((W // 2, 1525), "RAW FABRIC  •  COUTURE", font=serif_sub, fill=(245, 230, 200, 255), anchor="mm")
    elif caption:
        caption_font, clean_caption = resolve_caption_font_and_text(caption)
        display_text = wrap_caption_lines(clean_caption, 38)
        draw.rounded_rectangle([(50, 1545), (1030, 1745)], radius=24, fill=(15, 12, 10, 235), outline=(212, 175, 55, 255), width=3)
        draw.multiline_text((W // 2, 1645), display_text, font=caption_font, fill=(255, 246, 218, 255), anchor="mm", align="center", spacing=12)

    # Bottom Footer Banner (1755..1920)
    draw.rectangle([(0, 1755), (W, H)], fill=(12, 10, 9, 255))
    draw.line([(0, 1755), (W, 1755)], fill=(212, 175, 55, 255), width=3)
    draw.text((W // 2, 1812), location, font=serif_sub, fill=(245, 230, 200, 255), anchor="mm")
    draw.text((W // 2, 1865), "Custom Stitching  •  Bridal & Festive Collections", font=footer_sub, fill=(212, 175, 55, 255), anchor="mm")

    canvas.convert("RGB").save(out_path, "JPEG", quality=92)
    canvas.close()
@app.get("/")
def health():
    cleanup_old_renders()
    return {"status": "ok", "service": "Boutique FFmpeg Reel Renderer"}

@app.post("/render")
def render_reel(req: RenderRequest, x_api_key: str = Header(default="")):
    if RENDER_SECRET and x_api_key != RENDER_SECRET:
        raise HTTPException(status_code=401, detail="Invalid API Secret")

    cleanup_old_renders()
    job_id = str(uuid.uuid4())[:8]
    work_dir = os.path.join(OUTPUT_DIR, job_id)
    os.makedirs(work_dir, exist_ok=True)

    try:
        raw_hook = os.path.join(work_dir, "raw_hook.jpg")
        raw_l1 = os.path.join(work_dir, "raw_l1.jpg")
        raw_l2 = os.path.join(work_dir, "raw_l2.jpg")

        if not download_file(req.hook_cloth_url, raw_hook):
            raise HTTPException(status_code=400, detail="Failed to download hook_cloth_url")
        if not download_file(req.look1_url, raw_l1):
            raise HTTPException(status_code=400, detail="Failed to download look1_url")

        has_l2 = download_file(req.look2_url, raw_l2) if req.look2_url else False
        if not has_l2:
            shutil.copy(raw_l1, raw_l2)

        slide1 = os.path.join(work_dir, "slide1.jpg")
        slide2 = os.path.join(work_dir, "slide2.jpg")
        slide3 = os.path.join(work_dir, "slide3.jpg")

        make_framed_slide(raw_hook, slide1, req.boutique_name, req.location_line, req.hook_caption, True)
        make_framed_slide(raw_l1, slide2, req.boutique_name, req.location_line, req.caption_line1, False)
        make_framed_slide(raw_l2, slide3, req.boutique_name, req.location_line, req.caption_line2, False)

        clip1 = os.path.join(work_dir, "clip1.mp4")
        clip2 = os.path.join(work_dir, "clip2.mp4")
        clip3 = os.path.join(work_dir, "clip3.mp4")

        subprocess.run([
            "ffmpeg", "-y", "-threads", "1", "-loop", "1", "-framerate", "24", "-t", "4", "-i", slide1,
            "-vf", "fade=t=out:st=3.4:d=0.6,format=yuv420p",
            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "23", clip1
        ], check=True)

        subprocess.run([
            "ffmpeg", "-y", "-threads", "1", "-loop", "1", "-framerate", "24", "-t", "12", "-i", slide2,
            "-vf", "fade=t=in:st=0:d=0.6,fade=t=out:st=11.4:d=0.6,format=yuv420p",
            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "23", clip2
        ], check=True)

        subprocess.run([
            "ffmpeg", "-y", "-threads", "1", "-loop", "1", "-framerate", "24", "-t", "12", "-i", slide3,
            "-vf", "fade=t=in:st=0:d=0.6,format=yuv420p",
            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "23", clip3
        ], check=True)

        concat_list = os.path.join(work_dir, "concat.txt")
        with open(concat_list, "w") as f:
            f.write(f"file '{clip1}'\nfile '{clip2}'\nfile '{clip3}'\n")

        merged_video = os.path.join(work_dir, "merged.mp4")
        subprocess.run([
            "ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", concat_list,
            "-c", "copy", merged_video
        ], check=True)

        final_mp4 = os.path.join(OUTPUT_DIR, f"{job_id}_final.mp4")
        audio_file = os.path.join(work_dir, "audio.mp3")

        if req.audio_url and download_file(req.audio_url, audio_file):
            subprocess.run([
                "ffmpeg", "-y", "-i", merged_video, "-i", audio_file,
                "-t", "28", "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-shortest", final_mp4
            ], check=True)
        else:
            shutil.copy(merged_video, final_mp4)

        shutil.rmtree(work_dir, ignore_errors=True)
        return FileResponse(final_mp4, media_type="video/mp4", filename=f"reel_{job_id}.mp4")

    except Exception as e:
        shutil.rmtree(work_dir, ignore_errors=True)
        raise HTTPException(status_code=500, detail=str(e))
