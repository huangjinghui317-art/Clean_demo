
# 今日整洁榜 Clean Rank App

一个面向校园生活场景的轻量 Web App。用户可以上传宿舍、桌面、教室座位或学习空间照片，系统会调用智谱 GLM 视觉模型生成整洁度评分，并根据当天所有提交记录生成每日排行榜。

声明：本项目由CST2402班12组成员开发，作为劳动实践项目。

<img width="905" height="567" alt="image" src="https://github.com/user-attachments/assets/8bfc9e6f-1d53-4fdf-b1ea-7578f2f7b4f3" />


应用特点：

- 首页展示每日排行
- 支持用户输入姓名、时间并上传照片
- 图片真实保存到本地或服务器目录
- 上传记录真实写入本地数据文件，支持隔天访问
- 自动按日期和用户生成排行榜
- 同一用户同一天多次提交时，只保留最高分参与排行
- 调用智谱视觉模型生成整洁分数

---

## 1. 项目结构

目录结构如下：

```text
clean_rank_app/
├── app.py
├── requirements.txt
├── README.md
├── data/
│   └── daily_rank.csv          # 自动生成，保存排行数据
├── uploads/
│   └── 用户上传图片             # 自动保存上传图片
└── templates/
    └── index.html              # 前端页面
```

首次运行时，如果 `data/daily_rank.csv` 不存在，程序会自动创建。

---

## 2. 环境要求

建议使用：

```text
Python 3.10+
macOS / Linux / Windows 均可
```

依赖版本建议固定为：

```txt
Flask==3.0.3
Pillow==10.4.0
zai-sdk==0.2.2
```

---

## 3. 安装依赖

执行：

```bash
pip install -r requirements.txt
```

也可以直接执行：

```bash
pip install Flask==3.0.3 Pillow==10.4.0 zai-sdk==0.2.2
```
如果还缺别的库，则使用pip按需配置即可

---

## 4. 配置智谱 API Key

### macOS / Linux / zsh

在运行 `app.py` 的同一个终端窗口里执行：

```bash
export ZHIPU_API_KEY="你的智谱API_KEY"
export ZHIPU_VL_MODEL="glm-4.6v-flash"
```

此处需要您在智谱AI开放平台 http://bigmodel.cn/ 的控制台注册账号并拿到一个API_KEY

如果您实在不清楚如何操作，可以联系邮箱：huangjinghui1127@163.com

安全提醒：不要把 API Key 暴露给出您之外的任何人，因为这可能会对您产生收费。

然后运行：

```bash
python app.py
```

注意：`export` 只对当前终端窗口生效。关闭终端后需要重新设置。

### 检查是否设置成功

```bash
echo $ZHIPU_API_KEY
echo $ZHIPU_VL_MODEL
```

如果能看到你设置的内容，说明配置成功。


---

## 5. 启动应用

在项目目录中运行：

```bash
python app.py
```

终端出现类似信息：

```text
Running on http://127.0.0.1:7860
```

浏览器打开：

```text
http://127.0.0.1:7860
```

如果您希望其他终端设备也能访问这个网站，您可以

---


为了检验是否真的调用了智谱GLM大模型，您可以在上传图片后观察终端日志。

如果看到：

```text
[ZHIPU SCORE] 2026-05-20_204100_张同学_xxxxx.jpg: 86
```

说明智谱 API 调用成功。

如果看到：

```text
[WARN] 智谱评分失败，使用本地兜底评分：...
[LOCAL SCORE] ...
```

说明智谱调用失败，系统使用了本地兜底评分。
注意：若使用glm-4.6v-flash（免费），则很容易出现“该模型当前访问量过大，请您稍后再试”，并不是项目本身的问题



## 6. 本地分享给别人访问

如果只是给同学或老师临时体验，可以把本地服务通过隧道暴露到公网。

先开一个终端运行 Flask：

```bash
python app.py
```

另开一个终端：

```bash
ssh -R 80:127.0.0.1:7860 nokey@localhost.run
```

终端会生成一个公网地址和二维码，例如：

```text
https://xxxx.localhost.run
```

别人可以通过这个地址访问你的电脑。

注意：免费 SSH 隧道地址可能会变化，不适合长期二维码。
