# -*- coding: utf-8 -*-
"""silver_view_local.py —— 本地双击查看全部账号（角色名用中文，不用记 S 码）

用法：双击 web\\查看全部角色.bat
  · 优先读线上最新站点数据（R2 的 /silver-city/data.json，读不到再退回旧 GitHub Pages）
  · 再读不到就用本地 web\\site\\silver-city\\data.json / data.js
  · 生成 web\\silver_data\\view.html（含全部账号 + 中文角色名）并自动用浏览器打开
  · 纯本地 HTML，不依赖网络、不加载图片、不写任何东西回仓库
"""
import json
import os
import re
import sys
import time
import webbrowser

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
ROOT = os.path.dirname(HERE)
SITE_DATA = os.path.join(HERE, "site", "silver-city", "data.js")
OUT_HTML = os.path.join(HERE, "silver_data", "view.html")
PAGES_URL = "https://yue19861210.github.io/mho-ssr/hub/silver-city/data.js"   # R2 地址由 r2_config.json 优先

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass


def load_meta():
    """S 码 → {name, level, kind}（和网页同一份 SITE_ITEMS）"""
    try:
        import silver_web_push as sw
        out = {}
        for s, v in (sw.SITE_ITEMS or {}).items():
            out[str(s)] = {"name": v.get("name", ""), "level": v.get("level", ""),
                           "kind": v.get("kind", "角色")}
        return out
    except Exception:
        return {}


def fetch_remote():
    """读线上最新站点数据（R2 直出）→ dict"""
    urls = [PAGES_URL]
    try:
        import r2_push as gp
        repo, tok = gp.load_config()
        if repo:
            urls.insert(0, str(repo).rstrip("/") + "/silver-city/data.json")
    except Exception:
        pass
    import urllib.request
    for u in urls:
        if not u:
            continue
        try:
            req = urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=25) as r:
                txt = r.read().decode("utf-8", "ignore")
            t = txt.strip()
            if t.startswith("{"):
                return json.loads(t), "线上"
            m = re.search(r"window\.SILVER_DATA\s*=\s*(\{.*\});?\s*$", txt, re.S)
            if m:
                return json.loads(m.group(1)), "线上"
        except Exception:
            continue
    try:
        import r2_push as gp
        repo, tok = gp.load_config()
        if repo and tok:
            for p in ("hub/silver-city/data.json", "hub/silver-city/data.js"):
                try:
                    txt = gp.fetch_file_text(repo, tok, p, fresh=True)
                except Exception:
                    continue
                if not txt or not txt.strip():
                    continue
                if txt.strip().startswith("{"):
                    return json.loads(txt), "线上"
                m = re.search(r"window\.SILVER_DATA\s*=\s*(\{.*\});?\s*$", txt, re.S)
                if m:
                    return json.loads(m.group(1)), "线上"
    except Exception:
        pass
    return None, ""


def load_local():
    """本地站点缓存：先 data.json，再 data.js。"""
    for p in (os.path.join(HERE, "site", "silver-city", "data.json"), SITE_DATA):
        try:
            with open(p, encoding="utf-8") as f:
                txt = f.read()
            t = txt.strip()
            if t.startswith("{"):
                return json.loads(t)
            m = re.search(r"window\.SILVER_DATA\s*=\s*(\{.*\});?\s*$", txt, re.S)
            if m:
                return json.loads(m.group(1))
        except Exception:
            continue
    return None


def norm_roles(a, meta):
    """账号 → [{s, name, count, dup}]（兼容 dict / 字符串两种格式）"""
    out = []
    ri = a.get("role_images")
    if isinstance(ri, str):
        items = [x for x in ri.split(",") if x]
        for x in items:
            if "*" in x or "x" in x:
                pass
            out.append({"s": x, "count": 1, "dup": False})
    elif isinstance(ri, list):
        for r in ri:
            if isinstance(r, dict):
                out.append({"s": str(r.get("s") or ""), "count": int(r.get("count", 1) or 1),
                            "dup": bool(r.get("dup"))})
            else:
                out.append({"s": str(r), "count": 1, "dup": False})
    for r in out:
        m = meta.get(r["s"]) or {}
        r["name"] = m.get("name") or ("未知" + r["s"])
        r["kind"] = m.get("kind") or ("武器" if r["s"].startswith("12") else "角色")
    return out


HTML = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>白银之城 全部账号（本地查看）</title>
<style>
*{box-sizing:border-box}
body{margin:0;background:#0e1319;color:#e6ecf3;font:13px/1.5 "Microsoft YaHei",sans-serif}
.wrap{max-width:1280px;margin:0 auto;padding:14px}
h1{font-size:19px;margin:0 0 4px}
.sub{color:#8a99ab;font-size:12px;margin-bottom:10px}
.bar{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin-bottom:10px;position:sticky;top:0;background:#0e1319;padding:8px 0;z-index:5;border-bottom:1px solid #1f2933}
input,select{background:#0b1016;color:#e6ecf3;border:1px solid #27313d;border-radius:7px;padding:7px 10px;font-size:13px}
input{flex:1;min-width:220px}
.chips{display:flex;flex-wrap:wrap;gap:6px;margin-bottom:10px}
.chip{background:#18202a;border:1px solid #27313d;color:#c6d2df;border-radius:14px;padding:3px 11px;cursor:pointer;font-size:12px}
.chip.on{background:#2b2412;border-color:#f0b429;color:#f0b429}
.card{background:#141c25;border:1px solid #1f2933;border-radius:9px;padding:9px 11px;margin-bottom:7px}
.head{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-bottom:6px}
.tag{background:#1c2a3a;color:#7fc4ff;border-radius:4px;padding:1px 7px;font-size:11px}
.mtag{background:#f0b429;color:#0e1319;font-weight:800;border-radius:4px;padding:1px 6px;font-size:11px}
.code{font-weight:800;font-family:Consolas,monospace}
.roles{display:flex;flex-wrap:wrap;gap:5px}
.role{background:#0b1016;border:1px solid #243040;border-radius:6px;padding:2px 8px;font-size:12px;color:#dbe6f1}
.role.dup{border-color:#7a3330;color:#ff9a85}
.role.w{border-color:#2a4a6a;color:#8fd0ff}
.empty{color:#8595a6;padding:28px;text-align:center}
.pager{display:flex;gap:8px;justify-content:center;align-items:center;padding:14px;color:#8595a6}
button{background:#1b242e;color:#e6ecf3;border:1px solid #27313d;border-radius:6px;padding:5px 12px;cursor:pointer}
button:disabled{opacity:.4;cursor:default}
</style></head><body><div class="wrap">
<h1>白银之城 · 全部账号（本地查看）</h1>
<div class="sub" id="sub"></div>
<div class="bar">
  <input id="q" placeholder="搜索：账号编号 / 机器号 / 角色名（空格分隔多条件）">
  <select id="mach"><option value="">全部机器</option></select>
  <select id="kind"><option value="all">全部条目</option><option value="role">只看角色</option><option value="weapon">只看武器</option><option value="dup">只看含重复</option></select>
  <button id="reset">清空</button>
</div>
<div class="chips" id="chips"></div>
<div id="list"></div>
<div class="pager" id="pager"></div>
</div>
<script>
const RAW = __DATA__;
const META = __META__;
function rolesOf(a){
  const out=[];
  let ri=a.role_images;
  if(typeof ri==="string"){ ri=ri.split(",").filter(Boolean).map(s=>({s:s})); }
  if(!Array.isArray(ri)) ri=[];
  for(const r of ri){
    const s=String((r&&r.s)||""); if(!s) continue;
    const m=META[s]||{};
    out.push({s:s,name:m.name||("未知"+s),kind:m.kind||(s.startsWith("12")?"武器":"角色"),
              count:Number((r&&r.count)||1)||1,dup:!!(r&&r.dup)});
  }
  return out;
}
const ACCS=(RAW.accounts||[]).map(a=>({code:String(a.code||""),machine:String(a.machine||""),roles:rolesOf(a),dup:!!a.dup}));
const STATE={q:"",mach:"",kind:"all",picked:new Set(),page:1,size:100};
const $=id=>document.getElementById(id);
$("sub").textContent = "共 "+ACCS.length+" 个账号 · 线上更新 "+(RAW.updated||"") + " · 本地生成 "+__NOW__;
// 机器下拉
const machs=[...new Set(ACCS.map(a=>a.machine).filter(Boolean))].sort();
for(const m of machs){ const o=document.createElement("option"); o.value=m; o.textContent="机器 "+m; $("mach").appendChild(o); }
// 角色筛选 chips（按拥有数量排序）
const cnt={};
for(const a of ACCS) for(const r of a.roles) cnt[r.s]=(cnt[r.s]||0)+0;
const roleCount={};
for(const a of ACCS){ const seen=new Set(); for(const r of a.roles){ if(seen.has(r.s))continue; seen.add(r.s); roleCount[r.s]=(roleCount[r.s]||0)+1; } }
const roleList=Object.keys(roleCount).sort((x,y)=>roleCount[y]-roleCount[x]);
const nameOf=s=>(META[s]&&META[s].name)||("未知"+s);
function buildChips(){
  $("chips").innerHTML="";
  for(const s of roleList){
    const b=document.createElement("button");
    b.className="chip"+(STATE.picked.has(s)?" on":"");
    b.textContent=(META[s]&&META[s].kind==="武器"?"⚔ ":"")+nameOf(s)+"（"+roleCount[s]+"）";
    b.onclick=()=>{ STATE.picked.has(s)?STATE.picked.delete(s):STATE.picked.add(s); STATE.page=1; buildChips(); render(); };
    $("chips").appendChild(b);
  }
}
function match(a){
  if(STATE.mach && a.machine!==STATE.mach) return false;
  if(STATE.kind==="dup" && !a.dup) return false;
  if(STATE.kind==="role" && !a.roles.some(r=>r.kind==="角色")) return false;
  if(STATE.kind==="weapon" && !a.roles.some(r=>r.kind==="武器")) return false;
  for(const s of STATE.picked){ if(!a.roles.some(r=>r.s===s)) return false; }
  const kws=STATE.q.toLowerCase().split(/\\s+/).filter(Boolean);
  if(kws.length){
    const hay=(a.code+" "+a.machine+" "+a.roles.map(r=>r.name).join(" ")).toLowerCase();
    for(const k of kws) if(!hay.includes(k)) return false;
  }
  return true;
}
function render(){
  const res=ACCS.filter(match);
  const pages=Math.max(1,Math.ceil(res.length/STATE.size));
  STATE.page=Math.min(STATE.page,pages);
  const rows=res.slice((STATE.page-1)*STATE.size, STATE.page*STATE.size);
  $("list").innerHTML = rows.length ? rows.map(a=>
    '<div class="card"><div class="head">'+
      (a.machine?'<span class="mtag">'+a.machine+'</span>':'')+
      '<span class="code">#'+a.code+'</span>'+
      '<span class="tag">'+a.roles.length+' 条</span>'+
      (a.dup?'<span class="tag" style="color:#ff9a85;background:#2a1615">含重复</span>':'')+
    '</div><div class="roles">'+
      a.roles.map(r=>'<span class="role'+(r.dup?' dup':'')+(r.kind==='武器'?' w':'')+'">'+
        r.name+(r.count>1?' ×'+r.count:'')+'</span>').join("")+
    '</div></div>').join("") : '<div class="empty">没有符合条件的账号</div>';
  $("pager").innerHTML = res.length ?
    '<button id="prev"'+(STATE.page<=1?' disabled':'')+'>上一页</button>'+
    '<span>第 '+STATE.page+' / '+pages+' 页 · 共 '+res.length+' 个账号</span>'+
    '<button id="next"'+(STATE.page>=pages?' disabled':'')+'>下一页</button>' : '';
  if($("prev")) $("prev").onclick=()=>{ STATE.page--; render(); window.scrollTo(0,0); };
  if($("next")) $("next").onclick=()=>{ STATE.page++; render(); window.scrollTo(0,0); };
}
$("q").oninput=e=>{ STATE.q=e.target.value; STATE.page=1; render(); };
$("mach").onchange=e=>{ STATE.mach=e.target.value; STATE.page=1; render(); };
$("kind").onchange=e=>{ STATE.kind=e.target.value; STATE.page=1; render(); };
$("reset").onclick=()=>{ STATE.q="";STATE.mach="";STATE.kind="all";STATE.picked.clear();STATE.page=1;
  $("q").value="";$("mach").value="";$("kind").value="all"; buildChips(); render(); };
buildChips(); render();
</script></body></html>
"""


def main():
    meta = load_meta()
    d, src = fetch_remote()
    if not d:
        d = load_local()
        src = "本地缓存" if d else ""
    if not d:
        print("读不到 data.js（线上和本地都没有），请先联网或运行一次上传")
        input("按回车退出...")
        return
    for a in d.get("accounts") or []:
        a["role_images"] = norm_roles(a, meta)
    # 角色名表（含 catalog 兜底）
    for it in (d.get("catalog") or []):
        s = str(it.get("s") or "")
        if s and s not in meta:
            meta[s] = {"name": it.get("name") or "", "level": it.get("level") or "",
                       "kind": it.get("category") or "角色"}
        elif s and not meta[s].get("name"):
            meta[s]["name"] = it.get("name") or ""
    os.makedirs(os.path.dirname(OUT_HTML), exist_ok=True)
    html = (HTML
            .replace("__DATA__", json.dumps(d, ensure_ascii=False, separators=(",", ":")))
            .replace("__META__", json.dumps(meta, ensure_ascii=False, separators=(",", ":")))
            .replace("__NOW__", json.dumps(time.strftime("%Y-%m-%d %H:%M"))))
    with open(OUT_HTML, "w", encoding="utf-8") as f:
        f.write(html)
    n = len(d.get("accounts") or [])
    names = []
    for s in list(meta)[:0]:
        pass
    print("已生成: %s" % OUT_HTML)
    print("数据来源: %s | 账号: %d | 角色/武器种类: %d" % (src, n, len(meta)))
    for s in sorted(meta, key=lambda x: str(x)):
        v = meta[s]
        print("  %-10s %-8s %s" % (s, v.get("kind", ""), v.get("name", "")))
    try:
        webbrowser.open("file:///" + OUT_HTML.replace("\\", "/"))
    except Exception:
        pass
    print("\n浏览器已打开（如没自动打开，可手动双击 silver_data\\view.html）")
    time.sleep(1)


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print("出错:", type(e).__name__, e)
        input("按回车退出...")
