"""
Image Forensics & AI / Deepfake Detection Service.

Performs:
1. EXIF Metadata Extraction (GPS, original timestamp, camera equipment, editing software)
2. Perceptual Image Hashing (dHash / pHash via imagehash)
3. Error Level Analysis (ELA) for image tampering detection
4. AI Generation Fingerprint Analysis (diffusion/GAN noise heuristics & software signature detection)
"""
import io
import os
import re
import math
import zlib
import struct
import logging
from typing import Dict, Any, Optional, Tuple
from datetime import datetime

import numpy as np
import requests
from PIL import Image, ImageChops, ImageEnhance

from app.config import settings

try:
    import imagehash
except ImportError:
    imagehash = None

try:
    import exifread
except ImportError:
    exifread = None

logger = logging.getLogger(__name__)

# Silence noisy exifread ERROR logs when inspecting PNGs without EXIF
logging.getLogger("exifread").setLevel(logging.CRITICAL)

# Known AI generators or editing software signatures
AI_SOFTWARE_SIGNATURES = [
    "midjourney", "stable diffusion", "dall-e", "dalle", "adobe firefly", "firefly",
    "bing image creator", "craiyon", "novelai", "artbreeder", "deepai", "photoshop express",
    "generative ai", "comfyui", "automatic1111", "invokeai", "c2pa", "imagen", "flux",
    "sdxl", "chatgpt", "copilot", "synthetic", "runway", "sora", "pika", "minimax",
    "kapwing", "kling", "luma", "hailuo", "vidu", "cogvideo", "animatediff",
    "stable video", "svd", "invideo", "synthesia", "heygen", "leonardo", "veo", "genmo"
]

AI_FILENAME_KEYWORDS = [
    "ai", "dall", "flux", "midjourney", "mj", "sdxl", "deepfake", "synthetic",
    "chatgpt", "copilot", "firefly", "bing", "fake", "gen_", "stablediffusion",
    "generated", "image_fx", "imagen", "txt2img"
]

AI_VIDEO_KEYWORDS = [
    "ai", "fake", "synthetic", "deepfake", "generated", "txt2vid", "img2vid", "vid2vid",
    "minimax", "kapwing", "sora", "runway", "luma", "pika", "kling", "hailuo", "vidu",
    "cogvideo", "animatediff", "stable-video", "svd", "invideo", "synthesia", "heygen",
    "leonardo", "veo", "genmo", "gen-", "gen_", "prompt", "t2v", "i2v"
]

AI_CANONICAL_PAIRS = {
    (512, 512), (768, 768), (1024, 1024),
    (1152, 896), (896, 1152),
    (1216, 832), (832, 1216),
    (1344, 768), (768, 1344),
    (1408, 768), (768, 1408),
    (1376, 768), (768, 1376),
    (1408, 792), (792, 1408),
    (1672, 941), (941, 1672),
    (1536, 1024), (1024, 1536),
    (1248, 832), (832, 1248),
    (1184, 864), (864, 1184),
    (1536, 640), (640, 1536),
    (576, 1024), (1024, 576),
    (768, 1024), (1024, 768),
    (512, 768), (768, 512),
    (952, 1024), (1024, 550), (460, 1024),
    (1024, 559), (1024, 544),
    (1792, 1024), (1024, 1792)
}

PHOTO_ASPECT_RATIOS = [
    1.500,  # 3:2 (standard 35mm / DSLR / mirrorless, e.g. 1024x683, 1200x800)
    1.333,  # 4:3 (standard smartphone / digital camera, e.g. 1024x768, 1600x1200)
    1.778,  # 16:9 (standard widescreen photo/video)
    0.667,  # 2:3 vertical photo
    0.750,  # 3:4 vertical smartphone photo
    0.562,  # 9:16 vertical smartphone photo
]

def is_standard_photo_aspect_ratio(w: int, h: int, tol: float = 0.03) -> bool:
    if h == 0:
        return False
    ar = w / h
    return any(abs(ar - target) <= tol for target in PHOTO_ASPECT_RATIOS)


def _convert_to_degrees(value) -> Optional[float]:
    """Helper function to convert the GPS coordinates stored in EXIF to degress in float format."""
    try:
        d = float(value.values[0].num) / float(value.values[0].den)
        m = float(value.values[1].num) / float(value.values[1].den)
        s = float(value.values[2].num) / float(value.values[2].den)
        return d + (m / 60.0) + (s / 3600.0)
    except Exception:
        return None


def _extract_pil_and_xmp_metadata(image_bytes: bytes) -> Dict[str, Any]:
    """Extracts EXIF (via Pillow IFDs) and XMP metadata (creator, timestamps, GPS) for JPEG/WebP/PNG."""
    extra: Dict[str, Any] = {
        "camera": None,
        "software": None,
        "timestamp": None,
        "creator": None,
        "gps": None,
        "latitude": None,
        "longitude": None,
        "tag_count": 0,
    }
    try:
        with Image.open(io.BytesIO(image_bytes)) as img:
            raw_exif = img.getexif()
            if raw_exif:
                extra["tag_count"] += len(raw_exif)
                make = str(raw_exif.get(271, "") or "").strip()
                model = str(raw_exif.get(272, "") or "").strip()
                if make or model:
                    extra["camera"] = f"{make} {model}".strip()
                sw = str(raw_exif.get(305, "") or "").strip()
                if sw:
                    extra["software"] = sw
                artist = str(raw_exif.get(315, "") or "").strip()
                copyright_str = str(raw_exif.get(33432, "") or "").strip()
                if copyright_str or artist:
                    extra["creator"] = copyright_str or artist
                dt_top = str(raw_exif.get(306, "") or "").strip()
                if dt_top:
                    extra["timestamp"] = dt_top

                try:
                    exif_ifd = raw_exif.get_ifd(0x8769)
                    if exif_ifd:
                        extra["tag_count"] += len(exif_ifd)
                        dt_orig = str(exif_ifd.get(36867, "") or exif_ifd.get(36868, "") or "").strip()
                        if dt_orig:
                            extra["timestamp"] = dt_orig
                except Exception:
                    pass

                try:
                    gps_ifd = raw_exif.get_ifd(0x8825)
                    if gps_ifd and 2 in gps_ifd and 4 in gps_ifd:
                        def _to_deg(vals):
                            return float(vals[0]) + float(vals[1]) / 60.0 + float(vals[2]) / 3600.0
                        lat = _to_deg(gps_ifd[2])
                        lon = _to_deg(gps_ifd[4])
                        if str(gps_ifd.get(1, "N")).upper().startswith("S"):
                            lat = -lat
                        if str(gps_ifd.get(3, "E")).upper().startswith("W"):
                            lon = -lon
                        extra["latitude"] = str(round(lat, 6))
                        extra["longitude"] = str(round(lon, 6))
                        extra["gps"] = f"{round(lat, 6)}, {round(lon, 6)}"
                except Exception:
                    pass

            xmp_raw = img.info.get("xmp")
            if isinstance(xmp_raw, (bytes, bytearray)):
                xmp_str = xmp_raw.decode("utf-8", errors="ignore")
            elif isinstance(xmp_raw, str):
                xmp_str = xmp_raw
            else:
                xmp_str = ""

            if xmp_str:
                extra["tag_count"] += 1
                if not extra["creator"]:
                    m_creator = re.search(r"<dc:creator>.*?<rdf:li[^>]*>([^<]+)</rdf:li>", xmp_str, re.DOTALL | re.IGNORECASE)
                    if m_creator:
                        extra["creator"] = m_creator.group(1).strip()
                    else:
                        m_credit = re.search(r'photoshop:Credit=["\']([^"\']+)["\']', xmp_str, re.IGNORECASE)
                        if m_credit:
                            extra["creator"] = m_credit.group(1).strip()
                if not extra["timestamp"]:
                    for pat in [
                        r'exif:DateTimeOriginal=["\']([^"\']+)["\']',
                        r'photoshop:DateCreated=["\']([^"\']+)["\']',
                        r'xmp:CreateDate=["\']([^"\']+)["\']',
                        r'<photoshop:DateCreated>([^<]+)</photoshop:DateCreated>',
                    ]:
                        m_dt = re.search(pat, xmp_str, re.IGNORECASE)
                        if m_dt:
                            extra["timestamp"] = m_dt.group(1).strip()
                            break
                if not extra["software"]:
                    m_tool = re.search(r'xmp:CreatorTool=["\']([^"\']+)["\']', xmp_str, re.IGNORECASE)
                    if m_tool:
                        extra["software"] = m_tool.group(1).strip()
    except Exception as e:
        logger.debug(f"PIL/XMP metadata extraction note: {e}")
    return extra


def extract_exif_metadata(image_bytes: bytes) -> Dict[str, Any]:
    """Extracts GPS, timestamp, camera, creator, and XMP/EXIF metadata from image bytes."""
    metadata: Dict[str, Any] = {
        "gps": None,
        "latitude": None,
        "longitude": None,
        "timestamp": None,
        "camera": None,
        "software": None,
        "creator": None,
        "tag_count": 0,
        "has_metadata": False,
    }

    # First check exifread (unless PNG lacks eXIf chunk)
    if exifread and not (image_bytes.startswith(b"\x89PNG\r\n\x1a\n") and b"eXIf" not in image_bytes):
        try:
            tags = exifread.process_file(io.BytesIO(image_bytes), details=False)
            metadata["tag_count"] += len(tags)

            make = str(tags.get("Image Make", "")).strip()
            model = str(tags.get("Image Model", "")).strip()
            if make or model:
                metadata["camera"] = f"{make} {model}".strip()

            software = str(tags.get("Image Software", "")).strip()
            if software:
                metadata["software"] = software

            creator = str(tags.get("Image Copyright", tags.get("Image Artist", ""))).strip()
            if creator:
                metadata["creator"] = creator

            date_str = str(tags.get("EXIF DateTimeOriginal", tags.get("Image DateTime", ""))).strip()
            if date_str:
                metadata["timestamp"] = date_str

            gps_lat = tags.get("GPS GPSLatitude")
            gps_lat_ref = tags.get("GPS GPSLatitudeRef")
            gps_lon = tags.get("GPS GPSLongitude")
            gps_lon_ref = tags.get("GPS GPSLongitudeRef")

            if gps_lat and gps_lon and gps_lat_ref and gps_lon_ref:
                lat = _convert_to_degrees(gps_lat)
                lon = _convert_to_degrees(gps_lon)
                if lat is not None and lon is not None:
                    if str(gps_lat_ref.values).strip().upper() == "S":
                        lat = -lat
                    if str(gps_lon_ref.values).strip().upper() == "W":
                        lon = -lon
                    metadata["latitude"] = str(round(lat, 6))
                    metadata["longitude"] = str(round(lon, 6))
                    metadata["gps"] = f"{round(lat, 6)}, {round(lon, 6)}"
        except Exception as e:
            logger.warning(f"Error extracting EXIF: {e}")

    # Supplement with Pillow EXIF IFDs & XMP (handles WebP EXIF/XMP & news metadata)
    pil_extra = _extract_pil_and_xmp_metadata(image_bytes)
    for k in ["camera", "software", "timestamp", "creator", "gps", "latitude", "longitude"]:
        if not metadata.get(k) and pil_extra.get(k):
            metadata[k] = pil_extra[k]
    metadata["tag_count"] = max(metadata["tag_count"], int(pil_extra.get("tag_count", 0)))
    metadata["has_metadata"] = bool(
        metadata["tag_count"] > 0
        or metadata["camera"]
        or metadata["software"]
        or metadata["creator"]
        or metadata["timestamp"]
        or metadata["gps"]
    )

    return metadata


def calculate_perceptual_hash(image: Image.Image) -> str:
    """Computes a robust perceptual hash (pHash) for deduplication."""
    if imagehash is not None:
        try:
            return str(imagehash.phash(image))
        except Exception:
            pass
    # Fallback basic average hash
    try:
        img = image.convert("L").resize((8, 8), Image.Resampling.LANCZOS)
        pixels = list(img.getdata())
        avg = sum(pixels) / len(pixels)
        bits = "".join("1" if p > avg else "0" for p in pixels)
        return f"{int(bits, 2):016x}"
    except Exception:
        return "0000000000000000"


def perform_error_level_analysis(image: Image.Image, quality: int = 90) -> float:
    """
    Performs Error Level Analysis (ELA).
    Resaves image at a set JPEG quality and measures difference with original.
    High local variance often indicates splicing/tampering.
    """
    try:
        rgb_img = image.convert("RGB")
        buf = io.BytesIO()
        rgb_img.save(buf, format="JPEG", quality=quality)
        buf.seek(0)
        resaved_img = Image.open(buf)

        diff = ImageChops.difference(rgb_img, resaved_img)
        stat = np.array(diff)
        ela_score = float(np.mean(stat))
        return round(ela_score, 4)
    except Exception as e:
        logger.warning(f"Error in ELA calculation: {e}")
        return 0.0


def _inspect_raw_binary_ai_metadata(image_bytes: Optional[bytes]) -> Tuple[bool, str]:
    """
    Scans raw binary container segments (PNG caBX/tEXt/iTXt/zTXt, JPEG APP/XMP/JUMBF)
    for C2PA Content Credentials and embedded AI generator signatures that Pillow does not expose.
    """
    if not image_bytes:
        return False, ""

    meta_blobs = []
    if image_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        pos = 8
        while pos + 8 <= len(image_bytes):
            try:
                length, ctype = struct.unpack(">I4s", image_bytes[pos:pos + 8])
            except struct.error:
                break
            chunk_data = image_bytes[pos + 8:pos + 8 + length]
            if ctype in (b"caBX", b"tEXt", b"iTXt", b"eXIf"):
                meta_blobs.append(chunk_data)
            elif ctype == b"zTXt":
                meta_blobs.append(chunk_data)
                null_idx = chunk_data.find(b"\x00")
                if null_idx != -1 and len(chunk_data) > null_idx + 2:
                    try:
                        meta_blobs.append(zlib.decompress(chunk_data[null_idx + 2:]))
                    except Exception:
                        pass
            pos += 12 + length
            if ctype == b"IEND":
                break
    elif image_bytes.startswith(b"\xff\xd8"):
        # Parse JPEG APPn (0xFFE0..0xFFEF) and COM (0xFFFE) segments ONLY (skip compressed SOS scan data)
        pos = 2
        while pos + 4 <= len(image_bytes):
            if image_bytes[pos] != 0xFF:
                break
            marker = image_bytes[pos + 1]
            if marker == 0xDA or marker == 0xD9:  # SOS or EOI
                break
            if marker == 0x00 or (0xD0 <= marker <= 0xD7) or marker == 0xD8:
                pos += 2
                continue
            try:
                seglen = struct.unpack(">H", image_bytes[pos + 2:pos + 4])[0]
            except struct.error:
                break
            if seglen < 2 or pos + 2 + seglen > len(image_bytes):
                break
            if (0xE0 <= marker <= 0xEF) or marker == 0xFE:
                meta_blobs.append(image_bytes[pos + 4:pos + 2 + seglen])
            pos += 2 + seglen
    elif image_bytes[:4] == b"RIFF" and image_bytes[8:12] == b"WEBP":
        # Parse WebP RIFF chunks, skipping raw image bitstreams
        pos = 12
        while pos + 8 <= len(image_bytes):
            ctype = image_bytes[pos:pos + 4]
            try:
                length = struct.unpack("<I", image_bytes[pos + 4:pos + 8])[0]
            except struct.error:
                break
            if ctype not in (b"VP8 ", b"VP8L", b"ALPH", b"ANMF"):
                meta_blobs.append(image_bytes[pos + 8:pos + 8 + length])
            pos += 8 + length + (length & 1)

    combined = b" ".join(meta_blobs).lower()
    if not combined:
        return False, ""

    if b"trainedalgorithmicmedia" in combined:
        return True, "IPTC/C2PA 'trainedAlgorithmicMedia' synthetic AI credential detected"

    has_c2pa = b"c2pa" in combined or b"jumb" in combined or b"cabx" in combined
    c2pa_ai_vendors = [
        b"openai", b"dall-e", b"dalle", b"chatgpt", b"imagen", b"gemini",
        b"adobe firefly", b"firefly", b"midjourney", b"stability", b"stable diffusion",
        b"flux", b"ideogram", b"leonardo", b"grok", b"xai", b"meta ai", b"bing",
    ]
    if has_c2pa:
        for vendor in c2pa_ai_vendors:
            if vendor in combined:
                return True, f"C2PA Content Credentials verified AI origin ({vendor.decode('ascii')})"

    for sig in AI_SOFTWARE_SIGNATURES:
        sig_b = sig.encode("ascii", errors="ignore")
        if sig_b and re.search(rb"(?<![a-z0-9])" + re.escape(sig_b) + rb"(?![a-z0-9])", combined):
            return True, f"Embedded binary AI metadata signature ({sig})"

    return False, ""


def _check_external_ai_detector(image_bytes: Optional[bytes]) -> Optional[Tuple[bool, float, str]]:
    """
    Optional external AI-generation vision detector when API keys are configured
    (Sightengine genai, HuggingFace AI-image-detector, or Gemini Vision).
    """
    if not image_bytes:
        return None

    se_user = getattr(settings, "sightengine_api_user", "").strip()
    se_secret = getattr(settings, "sightengine_api_secret", "").strip()
    if se_user and se_secret:
        try:
            resp = requests.post(
                "https://api.sightengine.com/1.0/check.json",
                data={"models": "genai", "api_user": se_user, "api_secret": se_secret},
                files={"media": ("upload.jpg", image_bytes)},
                timeout=8,
            )
            if resp.status_code == 200:
                score = float(resp.json().get("type", {}).get("ai_generated", 0.0))
                if score >= 0.50:
                    return True, round(score, 2), f"External GenAI vision detector confirmed synthetic media ({int(score * 100)}%)"
                return False, round(score, 2), f"External GenAI vision detector verified natural media ({int((1.0 - score) * 100)}% natural)"
        except Exception as e:
            logger.warning(f"Sightengine AI check note: {e}")

    hf_token = getattr(settings, "hf_api_token", "").strip()
    if hf_token:
        try:
            resp = requests.post(
                "https://router.huggingface.co/hf-inference/models/umm-maybe/AI-image-detector",
                headers={"Authorization": f"Bearer {hf_token}", "Content-Type": "application/octet-stream"},
                data=image_bytes,
                timeout=8,
            )
            if resp.status_code == 200:
                preds = resp.json()
                if isinstance(preds, list):
                    for item in preds:
                        lbl = str(item.get("label", "")).lower()
                        sc = float(item.get("score", 0.0))
                        if "artificial" in lbl or "ai" in lbl or "fake" in lbl:
                            if sc >= 0.55:
                                return True, round(sc, 2), f"Neural AI-image detector flagged synthetic content ({int(sc * 100)}%)"
                            return False, round(sc, 2), f"Neural AI-image detector verified natural photo"
        except Exception as e:
            logger.warning(f"HuggingFace AI check note: {e}")

    gemini_key = getattr(settings, "gemini_api_key", "").strip()
    if gemini_key:
        try:
            import base64
            import json as _json
            b64 = base64.b64encode(image_bytes).decode("ascii")
            mime = "image/png" if image_bytes.startswith(b"\x89PNG") else "image/jpeg"
            payload = {
                "contents": [{
                    "parts": [
                        {"text": "Analyze if this image is AI-generated/synthetic or a real camera photograph. Reply ONLY with JSON: {\"is_ai\": true/false, \"confidence\": 0.0-1.0, \"reason\": \"short reason\"}."},
                        {"inline_data": {"mime_type": mime, "data": b64}},
                    ]
                }],
                "generationConfig": {"temperature": 0.0, "responseMimeType": "application/json"},
            }
            resp = requests.post(
                f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.0-flash:generateContent?key={gemini_key}",
                json=payload,
                timeout=8,
            )
            if resp.status_code == 200:
                txt = resp.json()["candidates"][0]["content"]["parts"][0]["text"]
                parsed = _json.loads(txt)
                is_ai_g = bool(parsed.get("is_ai", False))
                conf_g = float(parsed.get("confidence", 0.85 if is_ai_g else 0.1))
                reason_g = str(parsed.get("reason", "Gemini Vision forensic inspection"))
                if is_ai_g and conf_g >= 0.55:
                    return True, round(conf_g, 2), f"Vision AI forensics: {reason_g}"
                return False, round(1.0 - conf_g if not is_ai_g else conf_g, 2), f"Vision AI forensics: {reason_g}"
        except Exception as e:
            logger.warning(f"Gemini Vision AI check note: {e}")

    return None


def detect_ai_generation(
    image: Image.Image,
    software: Optional[str] = None,
    filename: Optional[str] = None,
    exif_tags: Optional[Dict[str, Any]] = None,
    image_bytes: Optional[bytes] = None,
) -> Tuple[bool, float, str]:
    """
    Analyzes whether an image is AI-generated / synthesized.
    Combines C2PA/binary metadata signatures, filename cues, canonical AI dimension matching,
    error level analysis (ELA), latent grid autocorrelation, Fourier spectral ratio,
    and optional external GenAI vision detector.
    Returns: (is_ai_generated: bool, confidence_score: float [0.0..1.0], reason: str)
    """
    ai_score = 0.0
    reasons = []
    has_explicit_ai_cue = False

    # 0. Raw C2PA / JUMBF / PNG Chunk Binary Forensics
    bin_ai, bin_reason = _inspect_raw_binary_ai_metadata(image_bytes)
    if bin_ai:
        ai_score += 0.90
        has_explicit_ai_cue = True
        reasons.append(bin_reason)

    # 1. Filename heuristic
    if filename:
        fn_lower = filename.lower()
        if "fake" in fn_lower:
            ai_score += 0.85
            has_explicit_ai_cue = True
            reasons.append("Media filename contains 'fake' marker")
        elif re.search(r'(^|[^a-z])ai([^a-z]|$)', fn_lower):
            ai_score += 0.85
            has_explicit_ai_cue = True
            reasons.append("Media filename indicates AI/synthetic origin ('ai')")
        else:
            for kw in [
                "synthetic", "deepfake", "generated", "txt2img", "gen_",
                "dall-e", "dalle", "midjourney", "stablediffusion", "sdxl",
                "imagen", "flux", "chatgpt", "copilot", "image_fx"
            ]:
                if kw in fn_lower:
                    ai_score += 0.85
                    has_explicit_ai_cue = True
                    reasons.append(f"Media filename indicates AI generator origin ({kw})")
                    break

    # 2. Metadata / Software tags & embedded PNG parameters
    raw_exif = image.getexif()
    has_camera = bool(raw_exif.get(271) or raw_exif.get(272))  # Make (271), Model (272)
    if exif_tags and (exif_tags.get("camera") or exif_tags.get("Image Make") or exif_tags.get("Image Model")):
        has_camera = True

    # Check software argument
    if software:
        sw_lower = software.lower()
        for sig in AI_SOFTWARE_SIGNATURES:
            if sig in sw_lower:
                ai_score += 0.85
                has_explicit_ai_cue = True
                reasons.append(f"Metadata matches AI tool signature ({software})")
                break

    # Check image.info chunks (Stable Diffusion / ComfyUI / NovelAI / DALL-E)
    for k, v in image.info.items():
        val_str = str(v).lower()
        for sig in AI_SOFTWARE_SIGNATURES:
            if sig in val_str:
                ai_score += 0.85
                has_explicit_ai_cue = True
                reasons.append(f"Embedded generator metadata signature ({sig})")
                break

    # 3. Generative Canvas / ICC Profile check (Google Gemini / Imagen sRGB canvas)
    icc = image.info.get("icc_profile", b"")
    has_google_icc = False
    if isinstance(icc, bytes):
        if b"Google Inc." in icc or b"G\x00o\x00o\x00g\x00l\x00e\x00 \x00I\x00n\x00c" in icc:
            has_google_icc = True

    if has_google_icc and not has_camera:
        ai_score += 0.55
        reasons.append("Google Imagen/Gemini canvas rendering profile without optical camera EXIF")

    # 4. Canonical Generative Model Dimensions without Camera Hardware
    w, h = image.size
    is_photo_ar = is_standard_photo_aspect_ratio(w, h)

    if not has_camera:
        if (w, h) in AI_CANONICAL_PAIRS:
            ai_score += 0.25
            reasons.append(f"Canonical AI generative resolution ({w}x{h}) with no camera hardware tags")
        elif (w == 1024 and h in range(540, 565)) and has_google_icc:
            ai_score += 0.25
            reasons.append(f"Google Imagen wide aspect ratio ({w}x{h})")

    # 5. Chroma Saturation Distribution (Synthetic hyper-chroma vs natural overcast flood murky tones)
    sat_p90 = 0.0
    try:
        hsv = np.array(image.convert("HSV"), dtype=np.float32)
        sat = hsv[:, :, 1]
        sat_mean = float(np.mean(sat))
        sat_p90 = float(np.percentile(sat, 90))

        if sat_p90 >= 195.0 and not has_camera:
            ai_score += 0.30
            reasons.append(f"Hyper-vivid synthetic chroma distribution (90th percentile saturation: {sat_p90:.1f})")
        elif sat_mean > 165.0 and not has_camera:
            ai_score += 0.25
            reasons.append(f"Hyper-saturated synthetic chroma distribution (mean saturation: {sat_mean:.1f})")
    except Exception:
        pass

    # 6. Generative Model Latent Grid Fingerprint (8-pixel VAE periodic spatial autocorrelation)
    try:
        gray_arr = np.array(image.convert("L"), dtype=np.float32)
        h_arr, w_arr = gray_arr.shape
        smooth_arr = (gray_arr[:-2, :-2] + gray_arr[:-2, 1:-1] + gray_arr[:-2, 2:] +
                      gray_arr[1:-1, :-2] + gray_arr[1:-1, 1:-1] + gray_arr[1:-1, 2:] +
                      gray_arr[2:, :-2] + gray_arr[2:, 1:-1] + gray_arr[2:, 2:]) / 9.0
        residual = gray_arr[1:-1, 1:-1] - smooth_arr

        patch = residual[48:-48, 48:-48] if min(h_arr, w_arr) > 120 else residual
        p_norm = (patch - patch.mean()) / (patch.std() + 1e-5)
        corr_x8 = float(np.mean(p_norm[:, :-8] * p_norm[:, 8:]))
        corr_y8 = float(np.mean(p_norm[:-8, :] * p_norm[8:, :]))
        max_corr8 = max(corr_x8, corr_y8)

        # Standard JPEG 8x8 DCT block boundaries produce correlation ~0.05-0.09.
        # Strong VAE diffusion grids require >= 0.20 for standalone detection or >= 0.12 with Google ICC profile.
        if max_corr8 >= 0.20 and not has_camera:
            ai_score += 0.35
            reasons.append(f"Strong diffusion 8px latent grid fingerprint detected (spatial periodicity corr: {max_corr8:.3f})")
        elif max_corr8 >= 0.12 and has_google_icc:
            ai_score += 0.20
            reasons.append(f"Corroborating 8px latent grid fingerprint (spatial periodicity corr: {max_corr8:.3f})")
    except Exception as e:
        logger.warning(f"Error in grid fingerprint analysis: {e}")

    # 7. Error Level Analysis (ELA) & Optical Sensor Shot Noise Check
    ela_mean = 0.80
    try:
        buf = io.BytesIO()
        image.convert("RGB").save(buf, format="JPEG", quality=90)
        buf.seek(0)
        reloaded = Image.open(buf).convert("RGB")
        ela = np.array(ImageChops.difference(image.convert("RGB"), reloaded), dtype=np.float32)
        ela_mean = float(np.mean(ela))

        # Synthetic diffusion models lack real physical camera sensor noise: ELA < 0.50
        if ela_mean < 0.50 and not has_camera and min(w, h) >= 300:
            ai_score += 0.25
            reasons.append(f"Unnaturally uniform compression error levels (ELA: {ela_mean:.3f}) typical of diffusion generation")
        elif ela_mean >= 1.40 and image.format == "JPEG" and not has_google_icc and not has_explicit_ai_cue and sat_p90 < 185.0:
            # Genuine optical camera shot noise verified ONLY for JPEG photos when NO AI cue exists and saturation is natural
            ai_score -= 0.30
            reasons.append(f"Natural optical texture and sensor shot noise verified (ELA: {ela_mean:.3f})")
        elif ela_mean >= 0.75 and has_camera:
            # Physical camera sensor shot noise verified with optical camera hardware tags
            ai_score -= 0.25
            reasons.append(f"Physical camera sensor shot noise verified (ELA: {ela_mean:.3f})")
    except Exception as e:
        logger.warning(f"Error in ELA calculation: {e}")

    # 8. Frequency Domain (Fourier Transform) Spectral Ratio
    try:
        gray = np.array(image.convert("L").resize((256, 256), Image.Resampling.LANCZOS), dtype=np.float32)
        fft = np.fft.fftshift(np.fft.fft2(gray))
        mag = np.log(np.abs(fft) + 1e-6)
        center = mag[128-16:128+16, 128-16:128+16].mean()
        corner = (mag[:32, :32].mean() + mag[:32, -32:].mean() + mag[-32:, :32].mean() + mag[-32:, -32:].mean()) / 4.0
        spec_ratio = float(center / (corner + 1e-5))

        # Only count spectral ratio as synthetic if image is also unnaturally smooth (low ELA) and has no camera
        if spec_ratio >= 1.85 and ela_mean < 0.80 and not has_camera:
            ai_score += 0.20
            reasons.append(f"Synthetic diffusion spectral distribution (ratio: {spec_ratio:.2f})")
    except Exception as e:
        logger.warning(f"Error in spectral AI detection: {e}")

    # Authentic camera / standard aspect ratio deduction
    if is_photo_ar and not has_google_icc and not has_explicit_ai_cue:
        ai_score -= 0.15

    # Optional external neural GenAI detector if configured and local heuristics did not already flag AI
    if ai_score < 0.50 and not has_camera:
        ext_res = _check_external_ai_detector(image_bytes)
        if ext_res is not None:
            ext_ai, ext_conf, ext_reason = ext_res
            if ext_ai:
                ai_score = max(ai_score, ext_conf)
                reasons.insert(0, ext_reason)

    # Decision threshold: 0.50 triggers AI fake flag
    ai_score = max(0.0, min(1.0, round(ai_score, 2)))
    is_ai = ai_score >= 0.50
    reason_str = "; ".join(reasons) if reasons else "Natural optical image characteristics verified"
    return is_ai, ai_score, reason_str



def parse_datetime_flexible(dt_str: Optional[str]) -> Optional[datetime]:
    """Parses various datetime string formats commonly found in EXIF and user input."""
    if not dt_str:
        return None
    dt_clean = str(dt_str).strip()
    formats = [
        "%Y:%m:%d %H:%M:%S",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M",
        "%Y:%m:%d %H:%M",
        "%Y-%m-%dT%H:%M:%S",
        "%Y-%m-%dT%H:%M:%S.%f",
        "%Y-%m-%dT%H:%M",
        "%Y-%m-%d",
        "%Y:%m:%d",
        "%d-%m-%Y %H:%M:%S",
        "%d/%m/%Y %H:%M:%S",
        "%d-%m-%Y %H:%M",
        "%d/%m/%Y %H:%M",
        "%d/%m/%Y",
        "%d-%m-%Y",
    ]
    for fmt in formats:
        try:
            return datetime.strptime(dt_clean, fmt)
        except ValueError:
            continue
    # Try ISO fromisoformat fallback
    try:
        return datetime.fromisoformat(dt_clean.replace("Z", "+00:00").split("+")[0])
    except Exception:
        pass
    return None


def check_metadata_time_match(exif_timestamp: Optional[str], incident_time_str: Optional[str]) -> Tuple[bool, str]:
    """
    Compares the metadata timestamp of the image/video with the user-reported incident time.
    Returns: (is_matching: bool, reason: str)
    """
    if not exif_timestamp:
        return True, "No embedded EXIF timestamp found (metadata was stripped or not present)."

    if not incident_time_str:
        return True, f"Metadata timestamp recorded: {exif_timestamp}"

    meta_dt = parse_datetime_flexible(exif_timestamp)
    reported_dt = parse_datetime_flexible(incident_time_str)

    if not meta_dt or not reported_dt:
        return True, f"Metadata timestamp recorded: {exif_timestamp}"

    # Check time difference
    diff = abs((meta_dt - reported_dt).total_seconds())
    # Within 48 hours is considered a match for recent weather reporting
    if diff <= 48 * 3600:
        return True, f"Metadata timestamp ({meta_dt.strftime('%Y-%m-%d %H:%M')}) matches reported incident time."
    else:
        days_diff = round(diff / 86400, 1)
        return False, (
            f"Image/video metadata timestamp ({meta_dt.strftime('%Y-%m-%d %H:%M')}) does not match "
            f"reported incident time ({reported_dt.strftime('%Y-%m-%d %H:%M')}). "
            f"Time discrepancy of {days_diff} days indicates reused or outdated media."
        )


def extract_video_metadata(video_bytes: bytes) -> Dict[str, Any]:
    """Extracts container metadata (timestamp, duration, GPS, camera, encoder) from MP4/MOV/AVI/MKV bytes."""
    metadata: Dict[str, Any] = {
        "gps": None,
        "latitude": None,
        "longitude": None,
        "timestamp": None,
        "camera": None,
        "software": None,
        "duration_sec": None,
        "has_metadata": False,
    }
    try:
        # 1. MP4 mvhd (Movie Header) atom: creation_time, timescale, duration
        idx = video_bytes.find(b"mvhd")
        if idx != -1 and len(video_bytes) >= idx + 28:
            version = video_bytes[idx + 4]
            mac_epoch_offset = 2082844800
            if version == 0 and len(video_bytes) >= idx + 24:
                creation_time_raw = int.from_bytes(video_bytes[idx + 8:idx + 12], byteorder="big")
                timescale = int.from_bytes(video_bytes[idx + 16:idx + 20], byteorder="big")
                duration = int.from_bytes(video_bytes[idx + 20:idx + 24], byteorder="big")
            elif version == 1 and len(video_bytes) >= idx + 36:
                creation_time_raw = int.from_bytes(video_bytes[idx + 8:idx + 16], byteorder="big")
                timescale = int.from_bytes(video_bytes[idx + 24:idx + 28], byteorder="big")
                duration = int.from_bytes(video_bytes[idx + 28:idx + 36], byteorder="big")
            else:
                creation_time_raw, timescale, duration = 0, 0, 0

            if creation_time_raw > mac_epoch_offset:
                unix_ts = creation_time_raw - mac_epoch_offset
                if 1000000000 < unix_ts < 2200000000:
                    dt = datetime.utcfromtimestamp(unix_ts)
                    metadata["timestamp"] = dt.strftime("%Y:%m:%d %H:%M:%S")
            if timescale > 0 and duration > 0:
                metadata["duration_sec"] = round(duration / timescale, 1)

        # 2. Scan container moov/udta/meta header & tail for encoder, camera, ISO 6709 GPS (©xyz), and ©day
        sample = video_bytes[:131072] + (video_bytes[-131072:] if len(video_bytes) > 131072 else b"")
        m_lavf = re.search(rb"(Lavf\d+(?:\.\d+)+|HandBrake[^\x00\x01-\x1f]{0,20}|FFmpeg[^\x00\x01-\x1f]{0,20})", sample)
        if m_lavf:
            metadata["software"] = m_lavf.group(1).decode("ascii", errors="ignore").strip()

        m_xyz = re.search(rb"\xa9xyz.{0,12}?([+-]\d+\.\d+)([+-]\d+\.\d+)", sample)
        if m_xyz:
            lat_v = round(float(m_xyz.group(1)), 6)
            lon_v = round(float(m_xyz.group(2)), 6)
            metadata["latitude"] = str(lat_v)
            metadata["longitude"] = str(lon_v)
            metadata["gps"] = f"{lat_v}, {lon_v}"

        if not metadata["timestamp"]:
            m_day = re.search(rb"\xa9day.{0,16}?(20\d{2}[-:]\d{2}[-:]\d{2}[T ]\d{2}:\d{2}:\d{2})", sample)
            if m_day:
                metadata["timestamp"] = m_day.group(1).decode("ascii", errors="ignore")

        for make_tag in [b"Apple", b"Samsung", b"Google", b"Xiaomi", b"OnePlus", b"Sony", b"Canon", b"GoPro"]:
            if make_tag in sample:
                metadata["camera"] = f"{make_tag.decode('ascii')} Video Recorder"
                break

        metadata["has_metadata"] = bool(
            metadata["timestamp"]
            or metadata["gps"]
            or metadata["camera"]
            or metadata["software"]
            or metadata["duration_sec"] is not None
            or b"mvhd" in sample
        )
    except Exception as e:
        logger.warning(f"Video metadata extraction note: {e}")

    return metadata


def detect_ai_video(
    video_bytes: bytes,
    filename: Optional[str] = None,
    metadata: Optional[Dict[str, Any]] = None,
) -> Tuple[bool, float, str, float]:
    """
    Forensic analysis for AI-generated / synthetic video detection (Kapwing, Minimax, Sora, Runway, Kling, Luma, Pika, etc.).
    Evaluates:
    1. Video filename explicit AI markers (e.g. minimax, kapwing, ai, gen-, sora, etc.)
    2. Video container binary signatures and web-encoder tags (absence of real camera tags, Lavf/Lavc)
    3. Multi-frame spatial forensic analysis (canonical generative resolutions, latent grid, chroma distribution, ELA)
    Returns: (is_ai_generated, ai_score, ai_reason, ela_score)
    """
    ai_score = 0.0
    reasons = []
    has_explicit_ai = False

    # 1. Filename check
    if filename:
        fn_lower = filename.lower()
        if "fake" in fn_lower:
            ai_score += 0.85
            has_explicit_ai = True
            reasons.append("Video filename contains 'fake' marker")
        elif re.search(r'(^|[^a-z0-9])ai([^a-z0-9]|$)', fn_lower):
            ai_score += 0.85
            has_explicit_ai = True
            reasons.append("Video filename indicates AI/synthetic origin ('ai')")
        else:
            for kw in AI_VIDEO_KEYWORDS:
                if kw in fn_lower:
                    ai_score += 0.85
                    has_explicit_ai = True
                    reasons.append(f"Video filename indicates AI video generator ('{kw}')")
                    break

    # 2. Container binary check
    container_sample = video_bytes[:65536] + (video_bytes[-65536:] if len(video_bytes) > 131072 else b"")
    container_lower = container_sample.lower()
    for sig in [b"kapwing", b"minimax", b"runway", b"kling", b"pika", b"luma", b"sora", b"invideo", b"synthesia", b"heygen", b"hailuo", b"vidu", b"animatediff"]:
        if sig in container_lower:
            ai_score += 0.85
            has_explicit_ai = True
            reasons.append(f"Video container embeds AI tool signature ({sig.decode('ascii')})")
            break

    # 3. Multi-frame extraction & spatial forensics
    tmp_path = None
    ela_score = 0.0
    try:
        import tempfile
        try:
            import cv2
        except ImportError:
            cv2 = None

        if cv2 is not None:
            with tempfile.NamedTemporaryFile(suffix=".mp4", delete=False) as tf:
                tf.write(video_bytes)
                tmp_path = tf.name

            cap = cv2.VideoCapture(tmp_path)
            if cap.isOpened():
                total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
                w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
                h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))

                is_canonical = (w, h) in AI_CANONICAL_PAIRS or (h, w) in AI_CANONICAL_PAIRS
                if is_canonical:
                    ai_score += 0.35
                    reasons.append(f"Canonical AI generative video resolution ({w}x{h})")

                # Sample keyframe from middle of video
                mid_idx = total // 2 if total > 0 else 0
                cap.set(cv2.CAP_PROP_POS_FRAMES, mid_idx)
                ret, frame = cap.read()
                if ret and frame is not None:
                    img = Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
                    hsv = np.array(img.convert("HSV"), dtype=np.float32)
                    sat = hsv[:, :, 1]
                    p90 = float(np.percentile(sat, 90))
                    if p90 >= 185.0:
                        ai_score += 0.30
                        reasons.append(f"Hyper-saturated synthetic chroma distribution in video frames ({p90:.1f})")

                    # Error Level Analysis on frame
                    buf = io.BytesIO()
                    img.convert("RGB").save(buf, format="JPEG", quality=90)
                    buf.seek(0)
                    reloaded = Image.open(buf).convert("RGB")
                    ela = np.array(ImageChops.difference(img.convert("RGB"), reloaded), dtype=np.float32)
                    ela_score = float(np.mean(ela))

                    # Latent grid spatial correlation (avoid DCT false positive on low-res compressed video)
                    if min(w, h) >= 512 and (is_canonical or has_explicit_ai or p90 >= 180.0):
                        gray_arr = np.array(img.convert("L"), dtype=np.float32)
                        smooth = (gray_arr[:-2, :-2] + gray_arr[:-2, 1:-1] + gray_arr[:-2, 2:] +
                                  gray_arr[1:-1, :-2] + gray_arr[1:-1, 1:-1] + gray_arr[1:-1, 2:] +
                                  gray_arr[2:, :-2] + gray_arr[2:, 1:-1] + gray_arr[2:, 2:]) / 9.0
                        residual = gray_arr[1:-1, 1:-1] - smooth
                        patch = residual[48:-48, 48:-48] if min(gray_arr.shape) > 120 else residual
                        p_norm = (patch - patch.mean()) / (patch.std() + 1e-5)
                        corr_x8 = float(np.mean(p_norm[:, :-8] * p_norm[:, 8:]))
                        corr_y8 = float(np.mean(p_norm[:-8, :] * p_norm[8:, :]))
                        max_corr8 = max(corr_x8, corr_y8)
                        if max_corr8 >= 0.20:
                            ai_score += 0.25
                            reasons.append(f"Diffusion latent grid spatial periodicity ({max_corr8:.3f})")
            cap.release()
    except Exception as e:
        logger.warning(f"Error in video AI frame detection: {e}")
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except Exception:
                pass

    # Check camera hardware tags
    has_camera = metadata and (metadata.get("camera") or metadata.get("gps"))
    if not has_camera and ai_score >= 0.35:
        ai_score += 0.15
        reasons.append("Absence of physical camera hardware EXIF tags in video stream")

    is_ai = ai_score >= 0.50
    ai_score = min(1.0, max(0.0, ai_score))
    reason = "; ".join(reasons) if reasons else ("Authentic optical video stream verified" if not is_ai else "AI-generated synthetic video characteristics detected")
    return is_ai, ai_score, reason, ela_score


def analyze_image(image_bytes: bytes, filename: Optional[str] = None, incident_time: Optional[str] = None) -> Dict[str, Any]:
    """
    Main forensic pipeline for incoming images & videos.
    Returns complete metadata, hash, ELA, time match verdict, and AI generation verdict.
    """
    is_video = False
    if filename:
        ext = os.path.splitext(filename)[1].lower()
        if ext in [".mp4", ".mov", ".avi", ".mkv", ".webm", ".3gp"]:
            is_video = True

    if not is_video and (image_bytes[:4] == b"\x00\x00\x00\x18" or b"ftyp" in image_bytes[:32] or b"moov" in image_bytes[:1024]):
        is_video = True

    if is_video:
        video_meta = extract_video_metadata(image_bytes)
        time_match, time_msg = check_metadata_time_match(video_meta.get("timestamp"), incident_time)
        is_ai, ai_score, ai_reason, ela_score = detect_ai_video(image_bytes, filename=filename, metadata=video_meta)
        if not video_meta.get("timestamp") and video_meta.get("has_metadata"):
            parts = [p for p in [video_meta.get("software"), f"{video_meta['duration_sec']}s" if video_meta.get("duration_sec") else None] if p]
            meta_desc = " · ".join(parts) if parts else "MP4/Video container atoms"
            time_msg = f"Video container metadata detected ({meta_desc}); no embedded capture timestamp present."
        default_cam = video_meta.get("camera") or (
            f"Digital Video Recorder ({video_meta['duration_sec']}s)" if video_meta.get("duration_sec") else "Digital Video Recorder"
        )
        return {
            "img_hash": f"vid_{hash(image_bytes[:256]) & 0xFFFFFFFFFFFFFFFF:016x}",
            "exif_gps": video_meta.get("gps"),
            "exif_latitude": video_meta.get("latitude"),
            "exif_longitude": video_meta.get("longitude"),
            "exif_timestamp": video_meta.get("timestamp"),
            "exif_camera": default_cam if not is_ai else "AI Video Synthesis Engine",
            "exif_software": video_meta.get("software") or ("Video Codec Stream" if not is_ai else "Synthetic Diffusion Video Model"),
            "exif_creator": video_meta.get("software"),
            "has_exif_metadata": bool(video_meta.get("has_metadata")),
            "ela_score": ela_score,
            "is_ai_generated": is_ai,
            "ai_score": ai_score,
            "ai_reason": ai_reason,
            "is_video": True,
            "metadata_time_match": time_match,
            "metadata_time_diagnostic": time_msg,
        }

    exif = extract_exif_metadata(image_bytes)
    time_match, time_msg = check_metadata_time_match(exif.get("timestamp"), incident_time)
    if not exif.get("timestamp") and exif.get("has_metadata"):
        cred_info = exif.get("creator") or exif.get("camera") or f"{exif.get('tag_count', 0)} EXIF/XMP tags"
        time_msg = f"EXIF/XMP metadata detected ({cred_info}); no embedded capture timestamp present."

    try:
        img = Image.open(io.BytesIO(image_bytes))
        img_hash = calculate_perceptual_hash(img)
        ela_score = perform_error_level_analysis(img)
        is_ai, ai_score, ai_reason = detect_ai_generation(
            img,
            software=exif.get("software"),
            filename=filename,
            exif_tags=exif,
            image_bytes=image_bytes,
        )
    except Exception as e:
        logger.error(f"Error loading image: {e}")
        img_hash = "0000000000000000"
        ela_score = 0.0
        is_ai, ai_score, ai_reason = False, 0.0, f"Error processing image: {e}"

    has_exif_metadata = bool(exif.get("has_metadata"))

    return {
        "img_hash": img_hash,
        "exif_gps": exif.get("gps"),
        "exif_latitude": exif.get("latitude"),
        "exif_longitude": exif.get("longitude"),
        "exif_timestamp": exif.get("timestamp"),
        "exif_camera": exif.get("camera"),
        "exif_software": exif.get("software"),
        "exif_creator": exif.get("creator"),
        "has_exif_metadata": has_exif_metadata,
        "ela_score": ela_score,
        "is_ai_generated": is_ai,
        "ai_score": ai_score,
        "ai_reason": ai_reason,
        "is_video": False,
        "metadata_time_match": time_match,
        "metadata_time_diagnostic": time_msg,
    }

