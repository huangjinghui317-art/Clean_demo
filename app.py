import base64
import csv
import hashlib
import io
import json
import os
import re
import threading
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from flask import Flask, flash, redirect, render_template, request, send_from_directory, url_for
from PIL import Image, ImageStat

try:
    from zai import ZhipuAiClient
except ImportError:
    ZhipuAiClient = None
"""
export ZHIPU_API_KEY="xxxxxxxxxxxxxxxxxxxx"
export ZHIPU_VL_MODEL="glm-4.6v-flash"
"""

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
# 智谱 GLM 视觉模型配置
# ============================================================

ZHIPU_API_KEY = os.environ.get("ZHIPU_API_KEY", "").strip()

# 默认使用轻量视觉模型。如果你的账号暂时不能用这个模型，可以改成 glm-4v-flash。
ZHIPU_VL_MODEL = os.environ.get("ZHIPU_VL_MODEL", "glm-4.6v-flash").strip()

ZHIPU_CLIENT = None
if ZHIPU_API_KEY and ZhipuAiClient is not None:
    ZHIPU_CLIENT = ZhipuAiClient(api_key=ZHIPU_API_KEY)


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
# 评分逻辑：智谱 API 视觉评分 + 本地兜底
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


def image_to_base64_for_zhipu(image_path: Path, max_side: int = 960, quality: int = 85) -> str:
    """
    将本地图片压缩后转为 Base64。
    这样可以降低请求体大小，也能减少视觉模型处理成本。
    """
    with Image.open(image_path) as img:
        img = img.convert("RGB")
        img.thumbnail((max_side, max_side))

        buffer = io.BytesIO()
        img.save(buffer, format="JPEG", quality=quality, optimize=True)

    return base64.b64encode(buffer.getvalue()).decode("utf-8")


def extract_score_from_text(text: str) -> int | None:
    """
    从模型返回中解析 score。

    理想返回：
    {
      "score": 83,
      "reason": "桌面较整洁，但局部有少量杂物。"
    }

    如果模型没有严格返回 JSON，则用正则兜底解析。
    """
    if not text:
        return None

    text = text.strip()

    try:
        data = json.loads(text)
        score = data.get("score")
        if score is not None:
            return clamp(float(score), 0, 100)
    except Exception:
        pass

    match = re.search(r'"?score"?\s*[:：]\s*(\d+(?:\.\d+)?)', text)
    if match:
        return clamp(float(match.group(1)), 0, 100)

    match = re.search(r'(\d{1,3})\s*分', text)
    if match:
        return clamp(float(match.group(1)), 0, 100)

    return None


def evaluate_image_local(image_path: Path) -> int:
    """
    本地兜底评分。

    当智谱 API 未配置、网络异常、模型返回异常时使用，
    防止用户提交后页面报错。
    """
    try:
        img = Image.open(image_path).convert("RGB")
        img.thumbnail((180, 180))

        stat = ImageStat.Stat(img)
        mean_rgb = stat.mean
        std_rgb = stat.stddev

        brightness = sum(mean_rgb) / 3.0
        contrast = sum(std_rgb) / 3.0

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
        return 60


CLEAN_SCORE_PROMPT = """
你是一个“校园生活空间整洁度评估助手”。

请只根据图片中的环境状态，对这张照片的整洁程度进行评分。图片可能是宿舍、桌面、教室座位、学习空间、走廊或其他校园生活场景。

评分范围：0-100 分。

评分维度：
1. 可见杂物：桌面、地面、床铺、椅子、角落是否有明显杂物堆积。
2. 物品归位：书本、衣物、外卖袋、纸箱、垃圾袋、生活用品是否摆放有序。
3. 卫生状态：是否有垃圾、污渍、明显灰尘、凌乱包装物。
4. 通行与使用：地面、桌面、座位是否还能正常使用，是否影响通行。
5. 整体观感：空间是否清爽、干净、有秩序。

评分参考：
95-100：非常整洁，几乎没有明显杂物，空间清爽。
88-94：比较整洁，只有少量可接受的生活痕迹。
76-87：基本整洁，但有一些可见杂物或局部凌乱。
60-75：有明显杂乱，需要整理，但还不算严重。
45-59：比较乱，杂物较多，影响观感或使用。
0-44：非常杂乱，垃圾、堆积物或卫生问题明显。

评分要求：
- 不要因为房间旧、光线差、装修简单而扣太多分。
- 不要评价人物外貌、身份、年龄、性别。
- 如果有人出镜，请忽略人物，只评价空间整洁度。
- 如果图片不是生活空间，也要根据“画面是否整洁有序”给出保守评分。
- 为了排行榜有区分度，不要所有图片都给 90 分以上。
- 请尽量让分数有区分度，不要过度集中在 85-95。
- 只返回 JSON，不要输出 Markdown，不要解释。

返回格式必须是：
{
  "score": 83,
  "reason": "一句简短原因"
}
"""


def evaluate_image_with_zhipu(image_path: Path) -> int:
    """
    调用智谱视觉模型，根据图片生成整洁评分。
    """
    if ZHIPU_CLIENT is None:
        raise RuntimeError(
            "智谱客户端未初始化。请确认已安装 zai-sdk==0.2.2，并设置 ZHIPU_API_KEY。"
        )

    img_base64 = image_to_base64_for_zhipu(image_path)

    response = ZHIPU_CLIENT.chat.completions.create(
        model=ZHIPU_VL_MODEL,
        messages=[
            {
                "role": "user",
                "content": [
                    {
                        "type": "image_url",
                        "image_url": {
                            "url": img_base64
                        }
                    },
                    {
                        "type": "text",
                        "text": CLEAN_SCORE_PROMPT
                    }
                ]
            }
        ],
        temperature=0.1,
        max_tokens=180,
    )

    content = str(response.choices[0].message.content).strip()
    score = extract_score_from_text(content)

    if score is None:
        raise ValueError(f"无法从智谱返回中解析 score，原始返回：{content}")

    return clamp(score, 0, 100)


def evaluate_image(image_path: Path) -> int:
    """
    主评分入口。

    优先调用智谱 GLM 视觉模型。
    如果 API 未配置、调用失败或模型返回异常，则自动使用本地兜底评分。
    """
    try:
        score = evaluate_image_with_zhipu(image_path)
        print(f"[ZHIPU SCORE] {image_path.name}: {score}")
        return score

    except Exception as e:
        print(f"[WARN] 智谱评分失败，使用本地兜底评分：{e}")
        score = evaluate_image_local(image_path)
        print(f"[LOCAL SCORE] {image_path.name}: {score}")
        return score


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

    if ZhipuAiClient is None:
        print("[WARN] 未安装 zai-sdk。请执行：pip install zai-sdk==0.2.2")

    if not ZHIPU_API_KEY:
        print("[WARN] 未设置 ZHIPU_API_KEY，将使用本地兜底评分。")

    print(f"[INFO] ZHIPU_VL_MODEL = {ZHIPU_VL_MODEL}")
    app.run(host="0.0.0.0", port=7860, debug=True)
