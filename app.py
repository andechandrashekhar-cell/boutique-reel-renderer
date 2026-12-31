import gc
import os
import re
import uuid
import shutil
import tempfile
import traceback
import subprocess
from typing import Optional
import requests
from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel
from PIL import Image, ImageDraw, ImageFont, ImageFilter

app = FastAPI(title="Boutique Reel Renderer", version="3.9")

API_SECRET = os.getenv("RENDER_API_SECRET", "").strip()

FONT_PATHS = {
    "telugu": "/usr/share/fonts/truetype/noto/NotoSansTelugu-Bold.ttf",
    "devanagari": "/usr/share/fonts/truetype/noto/NotoSansDevanagari-Bold.ttf",
    "tamil": "/usr/share/fonts/truetype/noto/NotoSansTamil-Bold.ttf",
    "kannada": "/usr/share/fonts/truetype/noto/NotoSansKannada-Bold.ttf",
    "latin_bold": "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
    "latin_reg": "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
}

SCRIPT_RANGES = {
    "telugu": (0x0C00, 0x0C7F),
    "devanagari": (0x0900, 0x097F),
    "tamil": (0x0B80, 0x0BFF),
    "kannada": (0x0C80, 0x0CFF),
}

class RenderRequest(BaseModel):
    boutique_name: str = "Pair2Style"
    location_line: str = "Kukatpally, Hyderabad"
    hook_cloth_url: str
    look1_url: str
    look2_url: str
    hook_caption: str = ""
    caption_line1: str = ""
    caption_line2: str = ""
    audio_url: Optional[str] = ""

def detect_script(text: str) -> str:
    counts = {k: 0 for k in SCRIPT_RANGES}
    for ch in text:
        cp = ord(ch)
        for script_name, (low, high) in SCRIPT_RANGES.items():
            if low <= cp <= high:
                counts[script_name] += 1
    best_script = max(counts, key=counts.get)
    if counts[best_script] > 0:
        return best_script
    return "latin_bold"

def sanitize_text_for_script(text: str) -> str:
    clean = (text or "").replace("&", " and ").strip()
    if not clean:
        return ""
    script = detect_script(clean)
    if script in SCRIPT_RANGES:
        low, high = SCRIPT_RANGES[script]
        clean = re.sub(r"[A-Za-z]+(?:[-_][A-Za-z]+)*", " ", clean)
        allowed_chars = []
        for ch in clean:
            cp = ord(ch)
            if (
                (low <= cp <= high)
                or ch.isdigit()
                or ch in " .,!?:;•|/()'\""
                or cp in (0x200C, 0x200D)
            ):
                allowed_chars.append(ch)
            elif ch == "-":
                allowed_chars.append(" ")
        clean = "".join(allowed_chars)
        clean = re.sub(r"\s{2,}", " ", clean).strip()
    return clean

def load_font(font_key: str, size: int) -> ImageFont.FreeTypeFont:
    path = FONT_PATHS.get(font_key, FONT_PATHS["latin_bold"])
    if not os.path.exists(path):
        path = FONT_PATHS["latin_bold"]
    try:
        return ImageFont.truetype(path, size=size)
    except Exception:
        return ImageFont.load_default()

def extract_drive_file_id(url: str) -> str:
    if not url:
        return ""
    m = re.search(r"/file/d/([a-zA-Z0-9_-]+)", url)
    if m:
        return m.group(1)
    m = re.search(r"[?&]id=([a-zA-Z0-9_-]+)", url)
    if m:
        return m.group(1)
    return ""

def download_file(url: str, dest_path: str) -> None:
    if not url:
        raise ValueError("Empty download URL provided.")
    file_id = extract_drive_file_id(url)
    if file_id:
        drive_host = "drive" + ".google.com"
        download_url = "https://" + drive_host + "/uc?export=download&id=" + file_id
    else:
        download_url = url

    session = requests.Session()
    resp = session.get(download_url, stream=True, timeout=45)
    resp.raise_for_status()

    for key, val in resp.cookies.items():
        if key.startswith("download_warning"):
            resp = session.get(f"{download_url}&confirm={val}", stream=True, timeout=45)
            resp.raise_for_status()
            break

    with open(dest_path, "wb") as f:
        for chunk in resp.iter_content(chunk_size=65536):
            if chunk:
                f.write(chunk)

def is_valid_image(path: str) -> bool:
    try:
        with Image.open(path) as im:
            im.verify()
        return True
    except Exception:
        return False
def wrap_text_lines(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont, max_width: int) -> list:
    words = text.split()
    if not words:
        return []
    lines = []
    current = words[0]
    for word in words[1:]:
        candidate = f"{current} {word}"
        bbox = draw.textbbox((0, 0), candidate, font=font)
        if (bbox[2] - bbox[0]) <= max_width:
            current = candidate
        else:
            lines.append(current)
            current = word
    lines.append(current)
    return lines[:2]

def fit_cover_image(img: Image.Image, target_w: int, target_h: int) -> Image.Image:
    src_w, src_h = img.size
    scale = max(target_w / src_w, target_h / src_h)
    new_w = max(target_w, int(round(src_w * scale)))
    new_h = max(target_h, int(round(src_h * scale)))
    resized = img.resize((new_w, new_h), Image.Resampling.LANCZOS)
    left = (new_w - target_w) // 2
    top = (new_h - target_h) // 2
    cropped = resized.crop((left, top, left + target_w, top + target_h))
    if cropped.size != (target_w, target_h):
        cropped = cropped.resize((target_w, target_h), Image.Resampling.LANCZOS)
    return cropped

def fit_contain_image(img: Image.Image, max_w: int, max_h: int) -> Image.Image:
    src_w, src_h = img.size
    scale = min(max_w / src_w, max_h / src_h)
    new_w = max(1, int(round(src_w * scale)))
    new_h = max(1, int(round(src_h * scale)))
    return img.resize((new_w, new_h), Image.Resampling.LANCZOS)

def compose_slide_frame(
    image_path: str,
    boutique_name: str,
    location_line: str,
    caption_text: str,
    out_path: str,
    is_full_bleed: bool = False,
) -> None:
    W, H = 1080, 1920
    gold = (228, 195, 130)
    cream = (248, 242, 230)
    dark_bg = (16, 13, 11)

    src = Image.open(image_path).convert("RGB")
    canvas = Image.new("RGB", (W, H), dark_bg)

    if is_full_bleed:
        bg = fit_cover_image(src, W, H)
        canvas.paste(bg, (0, 0))
        overlay = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        odraw = ImageDraw.Draw(overlay)
        odraw.rectangle([0, 0, W, 195], fill=(12, 10, 8, 215))
        odraw.rectangle([0, 1525, W, H], fill=(12, 10, 8, 225))
        canvas = Image.alpha_composite(canvas.convert("RGBA"), overlay).convert("RGB")
    else:
        blurred = fit_cover_image(src, W, H).filter(ImageFilter.GaussianBlur(radius=28))
        dimmer = Image.new("RGBA", (W, H), (14, 11, 9, 165))
        canvas = Image.alpha_composite(blurred.convert("RGBA"), dimmer).convert("RGB")

        frame_top, frame_bottom = 175, 1540
        frame_h = frame_bottom - frame_top
        frame_w = 960
        contained = fit_contain_image(src, frame_w, frame_h)
        paste_x = (W - contained.width) // 2
        paste_y = frame_top + (frame_h - contained.height) // 2

        draw_border = ImageDraw.Draw(canvas)
        draw_border.rectangle(
            [paste_x - 3, paste_y - 3, paste_x + contained.width + 3, paste_y + contained.height + 3],
            outline=gold,
            width=2,
        )
        canvas.paste(contained, (paste_x, paste_y))

    draw = ImageDraw.Draw(canvas)

    brand_font = load_font("latin_bold", 50)
    sub_font = load_font("latin_reg", 24)
    brand_clean = (boutique_name or "PAIR2STYLE").upper()
    b_box = draw.textbbox((0, 0), brand_clean, font=brand_font)
    draw.text(((W - (b_box[2] - b_box[0])) // 2, 42), brand_clean, font=brand_font, fill=gold)

    sub_text = "BESPOKE COUTURE STUDIO"
    s_box = draw.textbbox((0, 0), sub_text, font=sub_font)
    draw.text(((W - (s_box[2] - s_box[0])) // 2, 108), sub_text, font=sub_font, fill=cream)

    card_x1, card_y1, card_x2, card_y2 = 64, 1548, W - 64, 1742
    draw.rounded_rectangle(
        [card_x1, card_y1, card_x2, card_y2],
        radius=22,
        fill=(20, 16, 13),
        outline=gold,
        width=3,
    )

    clean_caption = sanitize_text_for_script(caption_text)
    if clean_caption:
        script_key = detect_script(clean_caption)
        cap_font = load_font(script_key, 40)
        lines = wrap_text_lines(draw, clean_caption, cap_font, (card_x2 - card_x1) - 64)
        line_h = 54
        total_h = len(lines) * line_h
        start_y = card_y1 + ((card_y2 - card_y1) - total_h) // 2 - 4
        for idx, line in enumerate(lines):
            l_box = draw.textbbox((0, 0), line, font=cap_font)
            lx = (W - (l_box[2] - l_box[0])) // 2
            draw.text((lx, start_y + idx * line_h), line, font=cap_font, fill=(255, 250, 240))

    loc_font = load_font("latin_bold", 26)
    tag_font = load_font("latin_reg", 23)
    loc_clean = (location_line or "Kukatpally, Hyderabad").strip()
    loc_box = draw.textbbox((0, 0), loc_clean, font=loc_font)
    draw.text(((W - (loc_box[2] - loc_box[0])) // 2, 1776), loc_clean, font=loc_font, fill=gold)

    tagline = "Custom Stitching  •  Bridal & Festive Collections"
    t_box = draw.textbbox((0, 0), tagline, font=tag_font)
    draw.text(((W - (t_box[2] - t_box[0])) // 2, 1818), tagline, font=tag_font, fill=cream)

    canvas.save(out_path, format="JPEG", quality=92)
    src.close()
    canvas.close()
@app.get("/")
def health_check():
    return {"status": "ok", "service": "boutique-reel-renderer", "version": "4.0"}

@app.post("/render")
def render_reel(req: RenderRequest, x_api_key: Optional[str] = Header(default="")):
    if API_SECRET and x_api_key != API_SECRET:
        raise HTTPException(status_code=401, detail="Invalid API key")

    work_dir = tempfile.mkdtemp(prefix="reel_")
    try:
        raw1 = os.path.join(work_dir, "raw1.jpg")
        raw2 = os.path.join(work_dir, "raw2.jpg")
        raw3 = os.path.join(work_dir, "raw3.jpg")

        download_file(req.look1_url, raw2)
        if not is_valid_image(raw2):
            return JSONResponse(status_code=400, content={"error": "look1_url is not a valid image", "url": req.look1_url})

        try:
            download_file(req.look2_url, raw3)
            if not is_valid_image(raw3):
                shutil.copyfile(raw2, raw3)
        except Exception:
            shutil.copyfile(raw2, raw3)

        try:
            download_file(req.hook_cloth_url, raw1)
            if not is_valid_image(raw1):
                shutil.copyfile(raw2, raw1)
        except Exception:
            shutil.copyfile(raw2, raw1)

        slide1 = os.path.join(work_dir, "slide1.jpg")
        slide2 = os.path.join(work_dir, "slide2.jpg")
        slide3 = os.path.join(work_dir, "slide3.jpg")

        compose_slide_frame(raw1, req.boutique_name, req.location_line, req.hook_caption, slide1, is_full_bleed=True)
        compose_slide_frame(raw2, req.boutique_name, req.location_line, req.caption_line1, slide2, is_full_bleed=False)
        compose_slide_frame(raw3, req.boutique_name, req.location_line, req.caption_line2, slide3, is_full_bleed=False)

        for p in (raw1, raw2, raw3):
            if os.path.exists(p):
                os.remove(p)
        gc.collect()

        has_audio = False
        raw_audio = os.path.join(work_dir, "raw_audio.mp3")
        trimmed_audio = os.path.join(work_dir, "trimmed_audio.m4a")
        if req.audio_url and req.audio_url.strip():
            try:
                download_file(req.audio_url.strip(), raw_audio)
                if os.path.exists(raw_audio) and os.path.getsize(raw_audio) > 1024:
                    trim_cmd = [
                        "ffmpeg", "-y", "-threads", "1",
                        "-stream_loop", "-1", "-i", raw_audio,
                        "-t", "28",
                        "-vn", "-ac", "1", "-ar", "44100",
                        "-c:a", "aac", "-b:a", "64k",
                        trimmed_audio,
                    ]
                    t_proc = subprocess.run(trim_cmd, capture_output=True, text=True, timeout=60)
                    if t_proc.returncode == 0 and os.path.exists(trimmed_audio) and os.path.getsize(trimmed_audio) > 512:
                        has_audio = True
            except Exception:
                has_audio = False
            finally:
                if os.path.exists(raw_audio):
                    os.remove(raw_audio)
                gc.collect()

        # Low-RAM Ken Burns cinema zoom-in on each slide (4s + 12s + 12s = 28s @ 24fps)
        filter_complex = (
            "[0:v]zoompan=z='min(zoom+0.0008,1.08)':d=96:x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s=1080x1920:fps=24[v0];"
            "[1:v]zoompan=z='min(zoom+0.0003,1.08)':d=288:x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s=1080x1920:fps=24[v1];"
            "[2:v]zoompan=z='min(zoom+0.0003,1.08)':d=288:x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s=1080x1920:fps=24[v2];"
            "[v0][v1][v2]concat=n=3:v=1:a=0,format=yuv420p[vout]"
        )

        out_mp4 = os.path.join("/tmp", f"reel_{uuid.uuid4().hex}.mp4")

        if has_audio:
            cmd = [
                "ffmpeg", "-y", "-threads", "1",
                "-i", slide1, "-i", slide2, "-i", slide3,
                "-i", trimmed_audio,
                "-filter_complex", filter_complex,
                "-map", "[vout]", "-map", "3:a",
                "-t", "28",
                "-c:v", "libx264", "-preset", "ultrafast", "-crf", "25",
                "-bufsize", "512k", "-maxrate", "1500k",
                "-c:a", "copy", "-shortest",
                out_mp4,
            ]
        else:
            cmd = [
                "ffmpeg", "-y", "-threads", "1",
                "-i", slide1, "-i", slide2, "-i", slide3,
                "-filter_complex", filter_complex,
                "-map", "[vout]",
                "-t", "28",
                "-c:v", "libx264", "-preset", "ultrafast", "-crf", "25",
                "-bufsize", "512k", "-maxrate", "1500k",
                "-an",
                out_mp4,
            ]

        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
        if proc.returncode != 0 or not os.path.exists(out_mp4):
            return JSONResponse(status_code=500, content={"error": "FFmpeg failed", "stderr": proc.stderr[-500:]})

        return FileResponse(out_mp4, media_type="video/mp4", filename="final_reel.mp4")
    except Exception as exc:
        return JSONResponse(
            status_code=500,
            content={"error": str(exc), "trace": traceback.format_exc()[-600:]},
        )
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)
        gc.collect()
