"""Extract and compress inline cover images from the public /sample report."""
import base64
import hashlib
import io
import os
import re
import tempfile
from pathlib import Path

SAFE_ASSET_NAME = re.compile(r'^[a-zA-Z0-9_-]+\.(?:webp|jpg|jpeg|png)$')
MEDIA_TYPES = {
    '.webp': 'image/webp',
    '.jpg': 'image/jpeg',
    '.jpeg': 'image/jpeg',
    '.png': 'image/png',
}
IMG_TAG = re.compile(r'<img\b[^>]*>', re.IGNORECASE)
DATA_SRC = re.compile(
    r'''(\bsrc\s*=\s*)(["'])data:image/(jpeg|jpg|png|webp);base64,([A-Za-z0-9+/=\s]+)\2''',
    re.IGNORECASE,
)
HAS_LOADING = re.compile(r'\bloading\s*=', re.IGNORECASE)
HAS_DECODING = re.compile(r'\bdecoding\s*=', re.IGNORECASE)
ASSET_REF = re.compile(r'''/sample-assets/([a-zA-Z0-9_-]+\.(?:webp|jpg|jpeg|png))''')

DEFAULT_MAX_DIM = 480
DEFAULT_QUALITY = 78


def _compress_image(raw: bytes, source_ext: str, *, max_dim: int, quality: int):
    """Resize preserving aspect ratio and encode lightweight WebP when Pillow is available."""
    try:
        from PIL import Image, ImageOps
    except ImportError:
        ext = 'jpg' if source_ext == 'jpeg' else source_ext
        return raw, ext, None, None
    resample = getattr(getattr(Image, 'Resampling', Image), 'LANCZOS')
    with Image.open(io.BytesIO(raw)) as opened:
        image = ImageOps.exif_transpose(opened)
        has_alpha = 'A' in image.getbands() or 'transparency' in image.info
        target_mode = 'RGBA' if has_alpha else 'RGB'
        if image.mode != target_mode:
            image = image.convert(target_mode)
        if max(image.size) > max_dim:
            image.thumbnail((max_dim, max_dim), resample)
        width, height = image.size
        buf = io.BytesIO()
        image.save(buf, format='WEBP', quality=quality, method=6)
        return buf.getvalue(), 'webp', width, height


def _atomic_write_bytes(path: Path, data: bytes, mode: int = 0o600):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.is_file() and path.stat().st_size == len(data):
        try:
            if path.read_bytes() == data:
                return
        except OSError:
            pass
    fd, tmp_name = tempfile.mkstemp(prefix='.tmp-', dir=str(path.parent))
    try:
        with os.fdopen(fd, 'wb') as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_name, mode)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _add_lazy_attrs(tag: str) -> str:
    extras = []
    if not HAS_LOADING.search(tag):
        extras.append('loading="lazy"')
    if not HAS_DECODING.search(tag):
        extras.append('decoding="async"')
    if not extras:
        return tag
    suffix = ' ' + ' '.join(extras)
    if tag.endswith('/>'):
        return tag[:-2].rstrip() + suffix + ' />'
    return tag[:-1] + suffix + '>'


def extract_sample_assets(
    html: str,
    assets_dir: Path,
    *,
    max_dim: int = DEFAULT_MAX_DIM,
    quality: int = DEFAULT_QUALITY,
):
    """Replace inline Base64 <img> covers with /sample-assets/ WebP files."""
    records = []

    def replace_tag(match):
        tag = match.group(0)
        src_match = DATA_SRC.search(tag)
        if not src_match:
            return tag
        source_ext = src_match.group(3).lower()
        b64_payload = re.sub(r'\s+', '', src_match.group(4))
        try:
            raw = base64.b64decode(b64_payload)
            if not raw:
                return tag
            out_bytes, out_ext, width, height = _compress_image(
                raw, source_ext, max_dim=max_dim, quality=quality
            )
        except Exception:
            return tag
        digest = hashlib.sha256(out_bytes).hexdigest()[:16]
        filename = f'cover-{digest}.{out_ext}'
        _atomic_write_bytes(assets_dir / filename, out_bytes)
        records.append({
            'filename': filename,
            'source_bytes': len(raw),
            'output_bytes': len(out_bytes),
            'width': width,
            'height': height,
        })
        updated = DATA_SRC.sub(rf'\1"/sample-assets/{filename}"', tag, count=1)
        return _add_lazy_attrs(updated)

    rewritten = IMG_TAG.sub(replace_tag, html)
    return rewritten, records


def optimize_public_sample(
    public_dir: Path,
    *,
    max_dim: int = DEFAULT_MAX_DIM,
    quality: int = DEFAULT_QUALITY,
):
    """Extract inline images in public/sample-report.html to public/sample-assets/."""
    report_path = public_dir / 'sample-report.html'
    html = report_path.read_text(encoding='utf-8')
    if 'class="report-editorial"' not in html:
        raise ValueError('sample-report.html 不是精编版报告（缺少 report-editorial 标记）。')
    before_bytes = len(html.encode('utf-8'))
    assets_dir = public_dir / 'sample-assets'
    rewritten, records = extract_sample_assets(
        html, assets_dir, max_dim=max_dim, quality=quality
    )
    after_bytes = len(rewritten.encode('utf-8'))
    if rewritten != html:
        mode = report_path.stat().st_mode & 0o777
        _atomic_write_bytes(report_path, rewritten.encode('utf-8'), mode=mode or 0o600)
    referenced = set(ASSET_REF.findall(rewritten))
    removed = []
    if assets_dir.is_dir():
        for child in assets_dir.iterdir():
            if child.is_file() and child.name.startswith('cover-') and child.name not in referenced:
                child.unlink()
                removed.append(child.name)
    total_asset_bytes = sum(
        (assets_dir / name).stat().st_size
        for name in referenced
        if (assets_dir / name).is_file()
    )
    return {
        'before_html_bytes': before_bytes,
        'after_html_bytes': after_bytes,
        'images_extracted': len(records),
        'referenced_assets': len(referenced),
        'total_asset_bytes': total_asset_bytes,
        'removed_stale': removed,
        'assets': records,
    }
