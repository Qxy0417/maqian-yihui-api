# 买前议会 v1 · Render 后端

FastAPI + SQLite，接口全部在 `/api` 下。这个目录就是 Render 的仓库根目录，`render.yaml` 已就绪。

## 本地先跑一遍

```bash
python -m venv venv
venv\Scripts\activate          # macOS / Linux: source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env            # 可选，填 AI 的地址和密钥
uvicorn app:app --host 0.0.0.0 --port 8000
```

跑起来后访问 `http://127.0.0.1:8000/api/meta`，能返回一坨 JSON 就对了。

## 部署到 Render

1. 把这个目录里的文件推到 GitHub 仓库（`.env` 别推，`.gitignore` 已经挡了）。
2. Render → **New → Blueprint**，选中这个仓库，它会读 `render.yaml`。
3. 在环境变量页面填 `AI_BASE_URL`、`AI_API_KEY`、`AI_MODEL`（不填也能跑，走规则模板），
   `ALLOW_ORIGINS` 填你的 Netlify 域名，例如 `https://maqian-yihui.netlify.app`。
4. Deploy 完成后拿到地址，形如 `https://maqian-yihui-api.onrender.com`，
   访问 `/api/meta` 自检，再把这个地址填回前端 `config.js` 的 `API_BASE`。

## 注意

- 免费实例 15 分钟没人访问就休眠，下次访问要等 30–60 秒冷启动。
- 免费实例的文件系统是临时的，**重启后 `data/app.db` 会回到初始演示数据**。
  要留数据就开一个持久盘，挂到 `/var/data`，再设置 `DATA_DIR=/var/data`。
- 密钥只放 Render 的环境变量里，不要写进代码，也不要放进前端。
