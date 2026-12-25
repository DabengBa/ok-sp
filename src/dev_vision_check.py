"""Offline visual annotation and verification CLI for dev-branch script iteration.

Reads sample frames (e.g. runtime/debug_frames/*.jpg), normalizes them to the
720p task canvas, runs selected built-in template banks, combat prompt probes,
custom ROI/point overlays, or arbitrary Python vision callables, and writes
UID-redacted annotated JPEG previews to runtime/vision_check/ alongside a
structured JSON report.

Usage examples:
    .venv\\Scripts\\python.exe src/dev_vision_check.py runtime/debug_frames --bank daily_hud --top 10
    .venv\\Scripts\\python.exe src/dev_vision_check.py sample.jpg --combat --roi 598,434,682,520:prompt
    .venv\\Scripts\\python.exe src/dev_vision_check.py sample.jpg --point 1280,720:center --coord 2560
    .venv\\Scripts\\python.exe src/dev_vision_check.py sample.jpg --callable my_task_vision:detect
"""
import argparse
import importlib
import json
import sys
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parent
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

import cv2
import numpy as np

from combat import hud_scores
from dev_telemetry import probe_prompts
from dev_tools import FRAME_SIZE, load_templates
from project_paths import ROOT
from screen import redact_preview_uid
from viewport import Viewport, task_frame


IMAGE_EXTS = {'.jpg', '.jpeg', '.png', '.bmp', '.webp'}


def read_image(path):
    """Load an image from any path (including non-ASCII Windows paths)."""
    data = np.fromfile(str(path), dtype=np.uint8)
    if data.size == 0:
        raise ValueError(f'Empty image file: {path}')
    img = cv2.imdecode(data, cv2.IMREAD_COLOR)
    if img is None:
        raise ValueError(f'Failed to decode image: {path}')
    return img


def write_image(path, image, quality=92):
    """Save a JPEG image to any path (including non-ASCII Windows paths)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    ok, buf = cv2.imencode('.jpg', image, [int(cv2.IMWRITE_JPEG_QUALITY), int(quality)])
    if not ok:
        raise RuntimeError(f'Failed to encode JPEG: {path}')
    path.write_bytes(buf.tobytes())
    return path


def normalize_to_720p(img):
    """Align raw capture to 1280x720 task frame via Viewport when possible."""
    try:
        layout = Viewport.detect(img)
        aligned = task_frame(layout.frame(img))
        return aligned, layout.label
    except ValueError:
        h, w = img.shape[:2]
        if (w, h) == FRAME_SIZE:
            return img.copy(), f'{w} x {h} (direct)'
        resized = cv2.resize(img, FRAME_SIZE, interpolation=cv2.INTER_AREA)
        return resized, f'{w} x {h} -> 1280 x 720 (resized)'


def match_templates(small, *, banks=None, min_score=0.5, hits_only=False, top=15, folder=None):
    """Match built-in npz templates against a 720p BGR frame."""
    specs = load_templates(folder=folder)
    wanted = None
    if banks and 'all' not in banks:
        wanted = set(banks)
    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
    results = []
    for spec in specs:
        if wanted is not None and spec.bank not in wanted and spec.source not in wanted:
            continue
        x1, y1, x2, y2 = spec.region
        tpl = spec.image
        th, tw = tpl.shape[:2]
        src = gray if tpl.ndim == 2 else small
        roi = src[y1:y2, x1:x2]
        if roi.shape[0] < th or roi.shape[1] < tw:
            continue
        res = cv2.matchTemplate(roi, tpl, cv2.TM_CCOEFF_NORMED)
        _, score, _, (mx, my) = cv2.minMaxLoc(res)
        score = float(score)
        hit = score >= spec.threshold
        if hits_only and not hit:
            continue
        if score < min_score and not hit:
            continue
        bx1, by1 = int(x1 + mx), int(y1 + my)
        bx2, by2 = int(bx1 + tw), int(by1 + th)
        cx_2560 = int(round((bx1 + bx2)))
        cy_2560 = int(round((by1 + by2)))
        results.append({
            'bank': spec.bank,
            'key': spec.key,
            'score': round(score, 4),
            'threshold': round(float(spec.threshold), 4),
            'hit': bool(hit),
            'box_720p': [bx1, by1, bx2, by2],
            'center_2560': [cx_2560, cy_2560],
        })
    results.sort(key=lambda r: (r['hit'], r['score']), reverse=True)
    return results[:max(1, int(top))] if top else results


def parse_roi(text, coord='720p'):
    """Parse 'x1,y1,x2,y2[:label]' into a 720p ROI dict."""
    coords_part, _, label = text.partition(':')
    parts = [int(float(v.strip())) for v in coords_part.split(',')]
    if len(parts) != 4:
        raise ValueError(f'Invalid ROI (expected x1,y1,x2,y2[:label]): {text}')
    scale = 0.5 if coord == '2560' else 1.0
    x1, y1, x2, y2 = [int(round(v * scale)) for v in parts]
    x1, x2 = max(0, min(x1, x2)), min(FRAME_SIZE[0], max(x1, x2))
    y1, y2 = max(0, min(y1, y2)), min(FRAME_SIZE[1], max(y1, y2))
    if x2 <= x1 or y2 <= y1:
        raise ValueError(f'Empty ROI after clamping: {text}')
    return {'box_720p': [x1, y1, x2, y2], 'label': label.strip() or f'roi_{x1}_{y1}'}


def parse_point(text, coord='720p'):
    """Parse 'x,y[:label]' into a 720p + 2560 point dict."""
    coords_part, _, label = text.partition(':')
    parts = [int(float(v.strip())) for v in coords_part.split(',')]
    if len(parts) != 2:
        raise ValueError(f'Invalid point (expected x,y[:label]): {text}')
    if coord == '2560':
        p2560 = [parts[0], parts[1]]
        p720 = [int(round(parts[0] * 0.5)), int(round(parts[1] * 0.5))]
    else:
        p720 = [parts[0], parts[1]]
        p2560 = [parts[0] * 2, parts[1] * 2]
    p720 = [max(0, min(FRAME_SIZE[0] - 1, p720[0])), max(0, min(FRAME_SIZE[1] - 1, p720[1]))]
    return {'point_720p': p720, 'point_2560': p2560, 'label': label.strip() or f'pt_{p720[0]}_{p720[1]}'}


def inspect_roi(small, roi):
    """Compute basic grayscale and BGR statistics inside a 720p ROI."""
    x1, y1, x2, y2 = roi['box_720p']
    patch = small[y1:y2, x1:x2]
    gray = cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY)
    mean_bgr = [round(float(v), 1) for v in patch.mean(axis=(0, 1))]
    return {
        'label': roi['label'],
        'box_720p': [x1, y1, x2, y2],
        'box_2560': [x1 * 2, y1 * 2, x2 * 2, y2 * 2],
        'gray_mean': round(float(gray.mean()), 2),
        'gray_std': round(float(gray.std()), 2),
        'gray_max': int(gray.max()),
        'bgr_mean': mean_bgr,
    }


def _normalize_callable_item(item, source_name):
    """Convert Seen or dict output from a custom vision callable into a uniform record."""
    if item is None:
        return None
    if isinstance(item, dict):
        rec = {
            'source': source_name,
            'label': str(item.get('label', '')),
            'action': str(item.get('action', '')),
        }
        if 'score' in item and item['score'] is not None:
            rec['score'] = round(float(item['score']), 4)
        if 'box_720p' in item and len(item['box_720p']) == 4:
            rec['box_720p'] = [int(v) for v in item['box_720p']]
        elif 'box' in item and len(item['box']) == 4:
            rec['box_720p'] = [int(v) for v in item['box']]
        pt = item.get('point_720p')
        if pt and len(pt) == 2:
            rec['point_720p'] = [int(pt[0]), int(pt[1])]
            rec['point_2560'] = [int(pt[0]) * 2, int(pt[1]) * 2]
        elif item.get('point') and len(item['point']) == 2:
            p2560 = [int(item['point'][0]), int(item['point'][1])]
            rec['point_2560'] = p2560
            rec['point_720p'] = [int(round(p2560[0] * 0.5)), int(round(p2560[1] * 0.5))]
        return rec
    if hasattr(item, 'label'):
        rec = {
            'source': source_name,
            'label': str(getattr(item, 'label', '')),
            'action': str(getattr(item, 'action', '')),
        }
        pt = getattr(item, 'point', ()) or ()
        if len(pt) == 2:
            p2560 = [int(pt[0]), int(pt[1])]
            rec['point_2560'] = p2560
            rec['point_720p'] = [int(round(p2560[0] * 0.5)), int(round(p2560[1] * 0.5))]
        return rec
    return {'source': source_name, 'value': str(item)}


def run_callables(small, specs):
    """Invoke 'module:func' callables on a 720p frame and normalize results."""
    outputs = []
    for spec in specs:
        mod_name, sep, attr_name = spec.partition(':')
        if not sep or not mod_name or not attr_name:
            raise ValueError(f'Invalid callable spec (expected module:func): {spec}')
        mod = importlib.import_module(mod_name)
        fn = getattr(mod, attr_name)
        raw = fn(small)
        if raw is None:
            continue
        items = raw if isinstance(raw, (list, tuple)) else [raw]
        for item in items:
            norm = _normalize_callable_item(item, spec)
            if norm is not None:
                outputs.append(norm)
    return outputs


def _draw_tag(pic, x, y, text, color):
    h, w = pic.shape[:2]
    tw = min(w - 4, max(40, len(text) * 7 + 8))
    ty = max(18, min(h - 4, y))
    tx = max(2, min(w - tw - 2, x))
    cv2.rectangle(pic, (tx, ty - 16), (tx + tw, ty + 2), (18, 18, 18), -1)
    cv2.putText(pic, text, (tx + 3, ty - 3), cv2.FONT_HERSHEY_SIMPLEX, 0.42, color, 1, cv2.LINE_AA)


def _draw_crosshair(pic, px, py, color, tag=''):
    h, w = pic.shape[:2]
    px = max(0, min(w - 1, int(px)))
    py = max(0, min(h - 1, int(py)))
    cv2.circle(pic, (px, py), 10, color, 2, cv2.LINE_AA)
    cv2.line(pic, (max(0, px - 16), py), (min(w - 1, px + 16), py), color, 1)
    cv2.line(pic, (px, max(0, py - 16)), (px, min(h - 1, py + 16)), color, 1)
    cv2.circle(pic, (px, py), 2, (255, 255, 255), -1)
    if tag:
        _draw_tag(pic, px + 12, py - 6, tag, color)


def annotate_frame(small, *, template_hits=(), combat_info=None, rois=(), points=(), callable_hits=(), title=''):
    """Return a UID-redacted 720p BGR image with all visual annotations drawn."""
    pic = np.ascontiguousarray(small.copy())
    redact_preview_uid(pic)

    if title:
        _draw_tag(pic, 6, 22, title, (235, 235, 235))

    for item in template_hits:
        x1, y1, x2, y2 = item['box_720p']
        color = (0, 220, 0) if item['hit'] else (0, 165, 255)
        cv2.rectangle(pic, (x1, y1), (x2, y2), color, 2)
        tag = f"{item['bank']}:{item['key']} {item['score']:.2f}"
        _draw_tag(pic, x1, max(20, y1 - 2), tag, color)

    if combat_info is not None:
        cv2.rectangle(pic, (598, 434), (682, 520), (255, 200, 0), 1)
        prompt = combat_info.get('prompt', {})
        for move, color in (('guard', (0, 255, 255)), ('dodge', (255, 100, 255))):
            m = prompt.get(move) or {}
            xy = m.get('xy') or []
            if len(xy) == 2:
                _draw_crosshair(pic, xy[0], xy[1], color, f"{move} k={m.get('key', 0):.2f} t={m.get('text', 0):.2f}")

    for roi in rois:
        x1, y1, x2, y2 = roi['box_720p']
        cv2.rectangle(pic, (x1, y1), (x2, y2), (255, 220, 0), 2)
        _draw_tag(pic, x1, max(20, y1 - 2), f"{roi['label']} m={roi['gray_mean']:.0f}", (255, 220, 0))

    for pt in points:
        px, py = pt['point_720p']
        _draw_crosshair(pic, px, py, (0, 80, 255), f"{pt['label']} ({px},{py})")

    for item in callable_hits:
        if 'box_720p' in item:
            x1, y1, x2, y2 = item['box_720p']
            cv2.rectangle(pic, (x1, y1), (x2, y2), (255, 0, 255), 2)
            _draw_tag(pic, x1, max(20, y1 - 2), item.get('label') or item.get('source', ''), (255, 0, 255))
        if 'point_720p' in item:
            px, py = item['point_720p']
            tag = item.get('label') or item.get('action') or item.get('source', '')
            _draw_crosshair(pic, px, py, (255, 0, 255), tag)

    return pic


def check_image(image_path, *, out_dir=None, banks=None, min_score=0.5, hits_only=False, top=15,
                combat=False, rois=(), points=(), callables=(), folder=None):
    """Run all requested offline checks on one image and save its annotated preview."""
    image_path = Path(image_path)
    raw = read_image(image_path)
    small, layout_label = normalize_to_720p(raw)

    template_hits = match_templates(
        small, banks=banks, min_score=min_score, hits_only=hits_only, top=top, folder=folder
    ) if banks else []

    combat_info = None
    if combat:
        combat_info = {
            'hud_scores': [round(float(x), 3) for x in hud_scores(small)],
            'prompt': probe_prompts(small),
        }

    roi_stats = [inspect_roi(small, r) for r in rois]
    callable_hits = run_callables(small, callables) if callables else []

    annotated_path = None
    if out_dir is not None:
        pic = annotate_frame(
            small,
            template_hits=template_hits,
            combat_info=combat_info,
            rois=roi_stats,
            points=points,
            callable_hits=callable_hits,
            title=f'{image_path.name} | {layout_label}',
        )
        annotated_path = str(write_image(Path(out_dir) / f'annotated_{image_path.stem}.jpg', pic))

    return {
        'image': str(image_path),
        'raw_shape': [int(raw.shape[0]), int(raw.shape[1])],
        'layout': layout_label,
        'annotated': annotated_path,
        'templates': template_hits,
        'combat': combat_info,
        'rois': roi_stats,
        'points': list(points),
        'callables': callable_hits,
    }


def collect_images(paths):
    """Expand file/directory arguments into a sorted list of image paths."""
    found = []
    for raw in paths:
        p = Path(raw)
        if p.is_dir():
            found.extend(sorted(f for f in p.iterdir() if f.is_file() and f.suffix.lower() in IMAGE_EXTS))
        elif p.is_file():
            found.append(p)
        else:
            raise FileNotFoundError(f'Image path not found: {raw}')
    return found


def main(argv=None):
    parser = argparse.ArgumentParser(description='Offline visual annotation & verification for ok-sp')
    parser.add_argument('inputs', nargs='*', default=[str(ROOT / 'runtime' / 'debug_frames')],
                        help='Image file(s) or directory (default: runtime/debug_frames)')
    parser.add_argument('--bank', default='', help='Comma-separated template bank stems (e.g. daily_hud,anchors) or "all"')
    parser.add_argument('--min-score', type=float, default=0.5, help='Minimum template score to report')
    parser.add_argument('--hits-only', action='store_true', help='Only report templates meeting their threshold')
    parser.add_argument('--top', type=int, default=15, help='Max template matches per image (0 = unlimited)')
    parser.add_argument('--combat', action='store_true', help='Run combat HUD + defense prompt probe')
    parser.add_argument('--roi', action='append', default=[], help='ROI box x1,y1,x2,y2[:label] (repeatable)')
    parser.add_argument('--point', action='append', default=[], help='Target point x,y[:label] (repeatable)')
    parser.add_argument('--coord', choices=('720p', '2560'), default='720p', help='Coordinate space for --roi/--point')
    parser.add_argument('--callable', action='append', default=[], help='Custom vision function module:func (repeatable)')
    parser.add_argument('--out-dir', default=str(ROOT / 'runtime' / 'vision_check'),
                        help='Output directory for annotated JPEGs (empty string disables saving)')
    parser.add_argument('--json-out', default='', help='Optional path to write full JSON report')
    args = parser.parse_args(argv)

    images = collect_images(args.inputs)
    banks = [b.strip() for b in args.bank.split(',') if b.strip()] if args.bank else None
    rois = [parse_roi(r, coord=args.coord) for r in args.roi]
    points = [parse_point(p, coord=args.coord) for p in args.point]
    out_dir = Path(args.out_dir) if args.out_dir else None

    reports = [
        check_image(
            img,
            out_dir=out_dir,
            banks=banks,
            min_score=args.min_score,
            hits_only=args.hits_only,
            top=args.top,
            combat=args.combat,
            rois=rois,
            points=points,
            callables=args.callable,
        )
        for img in images
    ]

    text = json.dumps(reports, ensure_ascii=False, indent=2)
    if args.json_out:
        out_path = Path(args.json_out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(text, encoding='utf-8')
    print(text)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
