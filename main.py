"""云端可行性验证应用 —— 公文写作助手上云前的全功能依赖检查。

每个 /check/* 端点对应正式项目的一项真实能力,全部通过即证明
完整项目(FastAPI + Postgres + python-docx + OpenAI 兼容流式)可在该平台正常运行。
环境变量:DATABASE_URL(Neon Postgres 连接串)、APP_PASSWORD(访问密码)。
"""
import datetime
import hashlib
import io
import json
import os
import sys
import time

from fastapi import BackgroundTasks, FastAPI, File, UploadFile
from fastapi.responses import HTMLResponse, StreamingResponse
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from auth import BasicAuthMiddleware

START_TS = time.time()
BOOT_ID = datetime.datetime.now().strftime("%m%d-%H%M%S")

app = FastAPI(title="公文助手云端验证")
app.add_middleware(BasicAuthMiddleware)


# ---------- 数据库(与正式项目同款:SQLAlchemy)----------

_engine = None


def get_engine():
    global _engine
    if _engine is None:
        from sqlalchemy import create_engine
        url = os.environ.get("DATABASE_URL", "")
        if not url:
            raise RuntimeError("未设置环境变量 DATABASE_URL")
        if url.startswith("postgres://"):
            url = url.replace("postgres://", "postgresql+psycopg://", 1)
        elif url.startswith("postgresql://"):
            url = url.replace("postgresql://", "postgresql+psycopg://", 1)
        _engine = create_engine(url, pool_pre_ping=True)
    return _engine


def db_exec(sql, params=None, fetch=False):
    from sqlalchemy import text
    with get_engine().begin() as conn:
        r = conn.execute(text(sql), params or {})
        return r.fetchall() if fetch else None


@app.get("/api/health")
def health():
    return {"ok": True}


@app.get("/check/basic")
def check_basic():
    rss = "?"
    try:
        with open("/proc/self/status") as f:
            for line in f:
                if line.startswith("VmRSS"):
                    rss = line.split(":")[1].strip()
    except OSError:
        pass
    return {
        "python": sys.version.split()[0],
        "内存占用": rss,
        "本进程已运行秒数": round(time.time() - START_TS, 1),
        "本次启动标识": BOOT_ID,
        "说明": "已运行秒数很小说明刚经历冷启动(平台闲时休眠属正常)",
    }


@app.get("/check/db")
def check_db():
    """建表→写→读;记录每次启动,历史启动记录跨休眠/重启保留 = 持久化成立。"""
    try:
        db_exec("CREATE TABLE IF NOT EXISTS verify_boot (id SERIAL PRIMARY KEY, boot_id TEXT, ts TIMESTAMPTZ DEFAULT now())")
        db_exec("INSERT INTO verify_boot (boot_id) VALUES (:b)", {"b": BOOT_ID})
        rows = db_exec("SELECT boot_id, ts FROM verify_boot ORDER BY id DESC LIMIT 8", fetch=True)
    except Exception as e:
        return {"数据库连接失败 ❌": f"{type(e).__name__}: {e}"}
    return {
        "写入并读回": "成功",
        "历史启动记录": [f"{r[0]} @ {r[1]:%m-%d %H:%M:%S}" for r in rows],
        "判定": "多次访问(隔天/休眠后)历史记录仍累积 → 数据持久化 ✅",
    }


@app.post("/check/upload")
async def check_upload(file: UploadFile = File(...)):
    """docx 上传 → python-docx 解析 → 原文件二进制存库 → 读回校验(正式项目素材入库同款链路)。"""
    data = await file.read()
    result = {"文件": file.filename, "大小KB": round(len(data) / 1024, 1)}
    if file.filename.lower().endswith(".docx"):
        from docx import Document as Docx
        paras = [p.text for p in Docx(io.BytesIO(data)).paragraphs if p.text.strip()]
        result["解析段落数"] = len(paras)
        result["首段预览"] = (paras[0][:50] + "…") if paras else "(空)"
    md5 = hashlib.md5(data).hexdigest()
    try:
        db_exec("CREATE TABLE IF NOT EXISTS verify_file (name TEXT, content BYTEA, md5 TEXT)")
        db_exec("DELETE FROM verify_file WHERE name = :n", {"n": file.filename})
        db_exec("INSERT INTO verify_file VALUES (:n, :c, :m)", {"n": file.filename, "c": data, "m": md5})
        back = db_exec("SELECT content FROM verify_file WHERE name = :n", {"n": file.filename}, fetch=True)
        result["原文件存库读回校验"] = "一致 ✅" if hashlib.md5(back[0][0]).hexdigest() == md5 else "不一致 ❌"
    except Exception as e:
        result["原文件存库读回校验"] = f"❌ {type(e).__name__}: {e}"
    return result


@app.get("/check/export")
def check_export():
    """python-docx 生成 .docx 下载(正式项目导出公文同款)。"""
    from docx import Document as Docx
    d = Docx()
    d.add_heading("云端导出验证", level=1)
    d.add_paragraph(f"生成时间:{datetime.datetime.now():%Y-%m-%d %H:%M:%S},能正常打开即通过。")
    buf = io.BytesIO()
    d.save(buf)
    buf.seek(0)
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": 'attachment; filename="verify.docx"'},
    )


def _sse(obj):
    return f"data: {json.dumps(obj, ensure_ascii=False)}\n\n"


@app.get("/check/sse")
def check_sse():
    """10 秒内每秒 1 条。若网页上逐条蹦出 = 网关不缓冲流式 ✅;若 10 秒后一次全出 = ❌。"""
    def gen():
        for i in range(1, 11):
            yield _sse({"type": "delta", "text": f"第 {i} 秒 "})
            time.sleep(1)
        yield _sse({"type": "done"})
    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


class LLMIn(BaseModel):
    base_url: str
    api_key: str
    model: str


@app.post("/check/llm")
def check_llm(body: LLMIn):
    """按填入的渠道真实发起流式调用(与正式项目 llm_client 同款 SDK 与写法),验证平台出口可达中转站。"""
    from openai import OpenAI
    client = OpenAI(base_url=body.base_url, api_key=body.api_key or "EMPTY",
                    timeout=120, max_retries=0,
                    default_headers={"User-Agent": "GongwenAssistant/0.1"})

    def gen():
        t0 = time.time()
        try:
            stream = client.chat.completions.create(
                model=body.model, stream=True,
                messages=[{"role": "user", "content": "请只回复十个字以内:云端验证成功"}],
            )
            for ev in stream:
                if ev.choices and ev.choices[0].delta and ev.choices[0].delta.content:
                    yield _sse({"type": "delta", "text": ev.choices[0].delta.content})
            yield _sse({"type": "done", "耗时秒": round(time.time() - t0, 1)})
        except Exception as e:
            yield _sse({"type": "error", "message": f"{type(e).__name__}: {e}"})
    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.get("/check/slow")
async def check_slow(seconds: int = 120):
    """静默挂起 N 秒后才返回(模拟公文生成的长请求)。中途被网关掐断 = ❌。"""
    seconds = min(seconds, 300)
    await run_in_threadpool(time.sleep, seconds)
    return {"挂起秒数": seconds, "结论": "网关未掐断长请求 ✅"}


@app.post("/check/bg")
def check_bg(tasks: BackgroundTasks):
    """后台任务:响应立即返回,任务睡 25 秒后写库(正式项目 AI 打标同款模式)。"""
    try:
        db_exec("CREATE TABLE IF NOT EXISTS verify_bg (id SERIAL PRIMARY KEY, boot_id TEXT, done_at TIMESTAMPTZ)")
    except Exception as e:
        return {"数据库连接失败 ❌": f"{type(e).__name__}: {e}"}
    marker = f"{BOOT_ID}-{int(time.time())}"

    def job():
        time.sleep(25)
        db_exec("INSERT INTO verify_bg (boot_id, done_at) VALUES (:b, now())", {"b": marker})

    tasks.add_task(job)
    return {"任务已提交": marker, "说明": "约 25 秒后点『查询后台任务』,能查到 = 后台任务存活 ✅"}


@app.get("/check/bg/status")
def check_bg_status():
    try:
        rows = db_exec("SELECT boot_id, done_at FROM verify_bg ORDER BY id DESC LIMIT 5", fetch=True)
    except Exception as e:
        return {"数据库连接失败 ❌": f"{type(e).__name__}: {e}"}
    return {"已完成的后台任务": [f"{r[0]} @ {r[1]:%H:%M:%S}" for r in rows] or ["(暂无)"]}


# ---------- 自测页面 ----------

PAGE = """<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>公文助手 · 云端可行性验证</title><style>
body{font-family:"Microsoft YaHei",sans-serif;max-width:780px;margin:24px auto;padding:0 14px;background:#f5f7fa}
h1{font-size:20px} .card{background:#fff;border:1px solid #e3e8ef;border-radius:8px;padding:14px 16px;margin:12px 0}
.card h3{margin:0 0 8px;font-size:15px} button{background:#409eff;color:#fff;border:0;border-radius:4px;padding:6px 14px;cursor:pointer;margin-right:8px}
button:disabled{background:#a0cfff} pre{background:#f6f8fa;padding:8px;border-radius:4px;white-space:pre-wrap;word-break:break-all;font-size:12px;min-height:18px}
input{border:1px solid #dcdfe6;border-radius:4px;padding:6px 8px;margin:3px 6px 3px 0;width:230px}
.ok{color:#67c23a;font-weight:bold}.bad{color:#f56c6c;font-weight:bold}</style></head><body>
<h1>公文写作助手 · 云端可行性验证</h1>
<p>逐项点击执行。<b>1-3 项自动检查已在页面打开时运行</b>;4-8 需要手动操作。全部 ✅ 即可开始正式迁移。</p>

<div class="card"><h3>1. 运行环境 / 冷启动 / 内存</h3><pre id="r-basic">检查中…</pre></div>
<div class="card"><h3>2. 数据库写读 + 跨休眠持久化(Neon Postgres)</h3><pre id="r-db">检查中…</pre></div>
<div class="card"><h3>3. SSE 流式不被缓冲 <span id="s-sse"></span></h3>
<pre id="r-sse">检查中…(应逐秒蹦字,10 秒结束)</pre></div>

<div class="card"><h3>4. docx 上传解析 + 原文件存库</h3>
<input type="file" id="f" accept=".docx"> <button onclick="doUpload()">上传验证</button><pre id="r-upload"></pre></div>

<div class="card"><h3>5. docx 生成导出</h3>
<button onclick="location.href='/check/export'">下载 verify.docx</button>
<span>能下载并用 Word/WPS 打开 = ✅</span></div>

<div class="card"><h3>6. 真实调用你的 LLM 渠道 <span id="s-llm"></span></h3>
<input id="burl" placeholder="渠道 base_url(如 https://xx/v1)">
<input id="bkey" placeholder="API Key" type="password">
<input id="bmodel" placeholder="模型名(如 deepseek-chat)">
<button onclick="doLLM()">流式测试</button><pre id="r-llm"></pre></div>

<div class="card"><h3>7. 长请求 120 秒不被掐断 <span id="s-slow"></span></h3>
<button id="btn-slow" onclick="doSlow()">开始(等 2 分钟)</button><pre id="r-slow"></pre></div>

<div class="card"><h3>8. 后台任务(AI 打标模式)</h3>
<button onclick="doBg()">提交后台任务</button><button onclick="bgStatus()">查询后台任务</button><pre id="r-bg"></pre></div>

<script>
const J=o=>JSON.stringify(o,null,1);
async function jget(u,el){try{const r=await fetch(u);document.getElementById(el).textContent=J(await r.json());}
catch(e){document.getElementById(el).textContent='❌ '+e;}}
jget('/check/basic','r-basic'); jget('/check/db','r-db');

async function sse(url,opt,el,badge){const out=document.getElementById(el),b=document.getElementById(badge);
out.textContent='';let n=0,t0=Date.now();
try{const r=await fetch(url,opt);const rd=r.body.getReader(),dec=new TextDecoder();let buf='';
while(true){const{done,value}=await rd.read();if(done)break;buf+=dec.decode(value,{stream:true});
let i;while((i=buf.indexOf('\\n\\n'))>=0){const line=buf.slice(0,i).replace(/^data: /,'');buf=buf.slice(i+2);
if(!line)continue;const d=JSON.parse(line);
if(d.type==='delta'){n++;out.textContent+=d.text;if(n===1)out.textContent+='  ←(首字到达 '+((Date.now()-t0)/1000).toFixed(1)+'s)\\n';}
else out.textContent+='\\n'+J(d);}}
if(b)b.innerHTML=n>1?'<span class=ok>✅ 逐条到达</span>':'<span class=bad>❌ 未逐条到达</span>';
}catch(e){out.textContent='❌ '+e;if(b)b.innerHTML='<span class=bad>❌</span>';}}
sse('/check/sse',{},'r-sse','s-sse');

async function doUpload(){const f=document.getElementById('f').files[0];
if(!f)return alert('先选一个 .docx 文件');const fd=new FormData();fd.append('file',f);
document.getElementById('r-upload').textContent='上传中…';
try{const r=await fetch('/check/upload',{method:'POST',body:fd});
document.getElementById('r-upload').textContent=J(await r.json());}
catch(e){document.getElementById('r-upload').textContent='❌ '+e;}}

function doLLM(){sse('/check/llm',{method:'POST',headers:{'Content-Type':'application/json'},
body:JSON.stringify({base_url:burl.value.trim(),api_key:bkey.value.trim(),model:bmodel.value.trim()})},'r-llm','s-llm');}

async function doSlow(){const b=document.getElementById('btn-slow');b.disabled=true;
document.getElementById('r-slow').textContent='请求已发出,静候 120 秒,期间不要刷新…';
try{const r=await fetch('/check/slow?seconds=120');document.getElementById('r-slow').textContent=J(await r.json());
document.getElementById('s-slow').innerHTML='<span class=ok>✅</span>';}
catch(e){document.getElementById('r-slow').textContent='❌ 被掐断:'+e;
document.getElementById('s-slow').innerHTML='<span class=bad>❌</span>';}b.disabled=false;}

async function doBg(){const r=await fetch('/check/bg',{method:'POST'});
document.getElementById('r-bg').textContent=J(await r.json());}
async function bgStatus(){const r=await fetch('/check/bg/status');
document.getElementById('r-bg').textContent=J(await r.json());}
</script></body></html>"""


@app.get("/", response_class=HTMLResponse)
def index():
    return PAGE
