import csv
import hashlib
import os
import re
import threading
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from flask import Flask, flash, redirect, render_template, request, send_from_directory, url_for
from PIL import Image, ImageStat


# ============================================================
# 可修改配置
# ============================================================

APP_TITLE = "今日整洁榜"

# 指定数据文件。部署云端时也可以用环境变量覆盖。
DATA_FILE = Path(os.environ.get("CLEAN_RANK_DATA_FILE", "data/daily_rank.csv"))

# 指定图片保存目录。部署云端时也可以用环境变量覆盖。
UPLOAD_DIR = Path(os.environ.get("CLEAN_RANK_UPLOAD_DIR", "uploads"))

# 允许上传的图片格式
ALLOWED_EXTENSIONS = {"jpg", "jpeg", "png", "webp"}

# 数据表头。普通用户界面不会看到这些技术字段。
CSV_HEADER = [
    "record_id",
    "date",
    "time",
    "name",
    "image_path",
    "score",
    "level",
    "title",
    "comment",
    "created_at",
]

# 简单线程锁，避免多人同时提交时写入冲突
WRITE_LOCK = threading.Lock()


app = Flask(__name__)
app.secret_key = os.environ.get("CLEAN_RANK_SECRET", "clean-rank-dev-secret")


# ============================================================
# 初始化与基础工具
# ============================================================

def ensure_storage() -> None:
    """确保数据目录、图片目录、数据文件都存在。"""
    DATA_FILE.parent.mkdir(parents=True, exist_ok=True)
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

    if not DATA_FILE.exists() or DATA_FILE.stat().st_size == 0:
        with DATA_FILE.open("w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=CSV_HEADER)
            writer.writeheader()


def allowed_file(filename: str) -> bool:
    if "." not in filename:
        return False
    ext = filename.rsplit(".", 1)[-1].lower()
    return ext in ALLOWED_EXTENSIONS


def safe_text(value: str, default: str = "user") -> str:
    """生成适合文件名使用的字符串，保留中文，过滤危险字符。"""
    value = (value or "").strip()
    if not value:
        value = default

    value = re.sub(r'[\\/:*?"<>|\s]+', "_", value)
    value = re.sub(r"_+", "_", value).strip("_")
    return value[:40] or default


def parse_datetime(value: str | None) -> datetime:
    """解析用户提交的时间；如果没有提交，则使用当前时间。"""
    if not value:
        return datetime.now()

    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return datetime.now()


def now_local_input_value() -> str:
    """HTML datetime-local 默认值。"""
    return datetime.now().strftime("%Y-%m-%dT%H:%M")


def today_string() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def make_record_id() -> str:
    return uuid4().hex[:12]


# ============================================================
# 评分逻辑
# ============================================================

def clamp(x: float, low: int = 0, high: int = 100) -> int:
    return max(low, min(high, int(round(x))))


def image_hash_bonus(image_path: Path) -> int:
    """
    给同一张图一个稳定的小扰动，避免所有相似图片分数过于集中。
    这不是随机数，同一图片每次结果一致。
    """
    data = image_path.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    return int(digest[:2], 16) % 7


def evaluate_image(image_path: Path) -> int:
    """
    轻量图像评分占位函数。

    它不是严格的神经网络模型，而是根据亮度、对比度、色彩稳定性、边缘复杂度做一个
    可运行的整洁度估计。后续如果你有 YOLO / CLIP / CNN 模型，只需要替换这个函数即可。

    返回：0-100 分
    """
    try:
        img = Image.open(image_path).convert("RGB")
        img.thumbnail((180, 180))

        stat = ImageStat.Stat(img)
        mean_rgb = stat.mean
        std_rgb = stat.stddev

        brightness = sum(mean_rgb) / 3.0
        contrast = sum(std_rgb) / 3.0

        # 灰度图用于估计边缘复杂度
        gray = img.convert("L")
        w, h = gray.size
        pixels = gray.load()

        edge_sum = 0
        count = 0
        step = 2

        for y in range(0, h - step, step):
            for x in range(0, w - step, step):
                dx = abs(pixels[x + step, y] - pixels[x, y])
                dy = abs(pixels[x, y + step] - pixels[x, y])
                edge_sum += dx + dy
                count += 2

        edge_complexity = edge_sum / max(count, 1)

        # 越接近明亮、不过曝、边缘不过度复杂，分数越高
        brightness_score = 100 - abs(brightness - 178) * 0.48
        contrast_score = 100 - abs(contrast - 48) * 0.72
        clutter_score = 100 - edge_complexity * 1.15

        raw = (
            brightness_score * 0.32
            + contrast_score * 0.23
            + clutter_score * 0.35
            + 10
            + image_hash_bonus(image_path)
        )

        return clamp(raw, 45, 100)

    except Exception:
        # 图片异常时给一个保底分，避免程序崩溃
        return 60


def level_title_comment(score: int) -> tuple[str, str, str]:
    if score >= 95:
        return (
            "极净状态",
            "当日最佳",
            "整体状态非常在线，空间清爽，几乎没有明显杂乱区域。",
        )
    if score >= 88:
        return (
            "高分整洁",
            "清爽玩家",
            "空间管理比较稳定，桌面和地面看起来都很舒服。",
        )
    if score >= 76:
        return (
            "稳定整洁",
            "状态在线",
            "基础不错，稍微收纳零碎物品后还有上升空间。",
        )
    if score >= 60:
        return (
            "轻度待整理",
            "继续加油",
            "还能看出生活痕迹，建议先处理可见杂物和桌面区域。",
        )
    return (
        "需要整理",
        "逆袭预备",
        "建议优先整理地面、桌面和垃圾袋区域，下一次很容易提升。",
    )


# ============================================================
# 数据读写
# ============================================================

def read_records() -> list[dict]:
    ensure_storage()

    rows = []
    with DATA_FILE.open("r", newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)

        for row in reader:
            try:
                row["score"] = int(float(row.get("score", 0)))
            except ValueError:
                row["score"] = 0

            rows.append(row)

    return rows


def append_record(record: dict) -> None:
    ensure_storage()

    with WRITE_LOCK:
        with DATA_FILE.open("a", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=CSV_HEADER)
            writer.writerow(record)


def daily_rank(records: list[dict], date: str) -> list[dict]:
    """
    同一个用户同一天多次上传，只取最高分。
    """
    best_by_name = {}

    for row in records:
        if row.get("date") != date:
            continue

        name = row.get("name", "").strip()
        if not name:
            continue

        old = best_by_name.get(name)
        if old is None or int(row["score"]) > int(old["score"]):
            best_by_name[name] = row

    ranked = sorted(
        best_by_name.values(),
        key=lambda r: int(r.get("score", 0)),
        reverse=True,
    )

    return ranked


def available_dates(records: list[dict]) -> list[str]:
    dates = sorted(
        {r.get("date") for r in records if r.get("date")},
        reverse=True,
    )
    today = today_string()

    if today not in dates:
        dates.insert(0, today)

    return dates


# ============================================================
# 路由
# ============================================================

@app.route("/")
def index():
    ensure_storage()

    selected_date = request.args.get("date") or today_string()
    records = read_records()
    rank = daily_rank(records, selected_date)

    best = rank[0] if rank else None
    avg = round(sum(int(r["score"]) for r in rank) / len(rank)) if rank else None
    dates = available_dates(records)

    return render_template(
        "index.html",
        app_title=APP_TITLE,
        selected_date=selected_date,
        today=today_string(),
        now_value=now_local_input_value(),
        rank=rank,
        best=best,
        avg=avg,
        count=len(rank),
        dates=dates,
    )


@app.route("/submit", methods=["POST"])
def submit():
    ensure_storage()

    name = request.form.get("name", "").strip()
    captured_at_raw = request.form.get("captured_at", "").strip()
    image = request.files.get("image")

    if not name:
        flash("请填写姓名。")
        return redirect(url_for("index"))

    if not image or image.filename == "":
        flash("请上传一张照片。")
        return redirect(url_for("index"))

    if not allowed_file(image.filename):
        flash("图片格式暂不支持，请上传 jpg、png 或 webp。")
        return redirect(url_for("index"))

    captured_at = parse_datetime(captured_at_raw)
    date_str = captured_at.strftime("%Y-%m-%d")
    time_str = captured_at.strftime("%H:%M:%S")

    ext = image.filename.rsplit(".", 1)[-1].lower()
    name_part = safe_text(name)
    record_id = make_record_id()

    filename = f"{date_str}_{captured_at.strftime('%H%M%S')}_{name_part}_{record_id}.{ext}"
    image_path = UPLOAD_DIR / filename
    image.save(image_path)

    score = evaluate_image(image_path)
    level, title, comment = level_title_comment(score)

    record = {
        "record_id": record_id,
        "date": date_str,
        "time": time_str,
        "name": name,
        "image_path": str(Path(UPLOAD_DIR.name) / filename),
        "score": score,
        "level": level,
        "title": title,
        "comment": comment,
        "created_at": datetime.now().isoformat(timespec="seconds"),
    }

    append_record(record)

    flash("已提交，今日排行已更新。")
    return redirect(url_for("index", date=date_str))


@app.route("/uploads/<path:filename>")
def uploaded_file(filename):
    return send_from_directory(UPLOAD_DIR, filename)


# ============================================================
# 启动
# ============================================================

if __name__ == "__main__":
    ensure_storage()
    app.run(host="0.0.0.0", port=7860, debug=True)