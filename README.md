# 赛博豆浆油条 · 每日晨间深度新闻播客

每天早上 **7:00 前** 自动在云端为你生成一期 **15–20 分钟双人对话式深度新闻播客** 与 **微信图文早报**：

- **开车直接听**：自动更新符合 Apple 播客规范的私有 RSS (`feed.xml`)，在 iPhone 自带「播客」App 订阅一次后，每天自动下载，上车连蓝牙 / CarPlay 直接开听。
- **手机直接看**：自动通过 PushPlus（或 Server酱）向微信推送图文早报，附带在线网页播放器与原文链接。
- **定制化体验**：
  - 节目名称：《赛博豆浆油条》（内置 `1400×1400` 定制封面）
  - 固定开场白：`早安，阿乐，今天是{月}月{日}号{星期}，接下来为你播报今天的赛博豆浆新闻。`
  - 覆盖五大板块：科技与 AI、财经与商业、国际时政、国内热点、行业深度与商业洞察 + 每日 3 条热点深度拆解。
- **近乎零成本 & 零运维**：GitHub Actions 免费云端定时运行 + GitHub Pages 免费托管 + Edge-TTS 免费双人神经网络语音 + 自动滚动清理 30 天前旧音频。

---

## 快速部署指南（约 5 分钟完成）

### 第 1 步：推送代码到你自己的 GitHub 仓库

在 GitHub 新建一个 **Public** 仓库（例如 `cyber-doujiang-podcast`），然后在本地项目目录执行：

```bash
cd /Users/yangming/.gemini/antigravity/scratch/daily-news-podcast
git init -b main
git add .
git commit -m "feat: init 赛博豆浆油条 daily news podcast"
git remote add origin https://github.com/<你的GitHub用户名>/<你的仓库名>.git
git push -u origin main
```

### 第 2 步：开启 GitHub Pages

1. 打开仓库页面 → **Settings** → **Pages**。
2. 在 **Build and deployment** → **Source** 选择 **Deploy from a branch**。
3. Branch 选择 `main`，目录选择 **`/docs`**，点击 **Save**。
4. 稍等约 1 分钟，你的播客站点地址即生效：
   `https://<你的GitHub用户名>.github.io/<你的仓库名>/`
   你的 Apple 播客订阅地址为：
   `https://<你的GitHub用户名>.github.io/<你的仓库名>/feed.xml`

### 第 3 步：配置 2 个免费 GitHub Secrets

打开仓库页面 → **Settings** → **Secrets and variables** → **Actions** → **New repository secret**，添加以下 2 项：

| Secret 名称 | 是否必填 | 获取方式 |
| --- | --- | --- |
| `GEMINI_API_KEY` **或** `DEEPSEEK_API_KEY` | **二选一必填** | 推荐 [Google AI Studio](https://aistudio.google.com/) 免费申请 `GEMINI_API_KEY`；或 [DeepSeek 开放平台](https://platform.deepseek.com/) 申请 `DEEPSEEK_API_KEY`（中文播客文笔极佳，每月约 1~2 元） |
| `PUSHPLUS_TOKEN` | **推荐** | 微信扫码登录 [PushPlus](https://www.pushplus.plus/) 免费获取 Token（每日 200 条额度，直接推到微信） |
| `SERVERCHAN_KEY` | 可选 | 如更习惯用 Server酱，可填此项替代或叠加 PushPlus |

> 提示：若同时配置了 `DEEPSEEK_API_KEY` 与 `GEMINI_API_KEY`，默认优先使用 DeepSeek；你也可以在 Secrets 中添加 `LLM_PROVIDER`（值为 `gemini` 或 `deepseek`）指定切换。

### 第 4 步：立即手动实测一次

1. 打开仓库页面 → **Actions** → 左侧选择 **Daily Cyber Doujiang Podcast**。
2. 点击右侧 **Run workflow** → 绿色按钮 **Run workflow**。
3. 等待约 3–5 分钟运行变绿：
   - 你的微信会收到第一份《赛博豆浆油条》图文早报；
   - 访问 GitHub Pages 网页即可在线试听 15–20 分钟双人语音。

### 第 5 步：在 iPhone「Apple 播客」订阅（只需操作一次）

1. 打开 iPhone 自带的 **播客 (Podcasts)** App。
2. 点击底部 **资料库** → 点击右上角 **`...`** → 选择 **通过 URL 关注节目...**。
3. 粘贴你的 RSS 地址：`https://<你的GitHub用户名>.github.io/<你的仓库名>/feed.xml`，点击 **关注**。
4. 建议在节目页面右上角 `...` → **设置** 中确认开启「自动下载」，以后每天早上 7:00 前手机就会自动把当天热乎的播客下好，上车连蓝牙/CarPlay 直接听！

---

## 日常自定义

- **增删新闻源**：编辑 `config/sources.yaml`，支持任意标准 RSS / Atom 链接。
- **修改主播音色、语速或保留天数**：编辑 `config/podcast.yaml`。
- **调整每日推送时间**：编辑 `.github/workflows/daily_podcast.yml` 中的 `cron` 表达式（当前为 UTC `25 22 * * *`，即北京时间每天早上 **06:25** 启动，07:00 前送达）。
