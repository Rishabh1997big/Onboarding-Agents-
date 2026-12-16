"""Shared page layout in the BigStep HRMS style (docs/UI_STYLE.md).

Server-rendered HTML with no build step: dark navy by default, a light theme
the user can switch to, a sidebar, cards, tables and status badges.
"""

from __future__ import annotations

from html import escape

FONT_LINK = (
    '<link rel="preconnect" href="https://fonts.googleapis.com">'
    '<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>'
    '<link href="https://fonts.googleapis.com/css2?family=DM+Sans:opsz,wght@9..40,400;9..40,500;'
    '9..40,600;9..40,700&display=swap" rel="stylesheet">'
)

CSS = """
:root{
  --bg:#0b1120; --side:#161e2e; --head:#151d2c; --card:#1a2334; --card-2:#202a3d;
  --line:#273246; --text:#f1f5f9; --text-2:#cbd5e1; --muted:#8b96a8;
  --blue:#2563eb; --blue-hi:#3b82f6; --blue-tint:rgba(59,130,246,.14);
  --hero:linear-gradient(120deg,#2f7cf6 0%,#1d5fd6 100%);
  --green:#22c55e; --green-tint:rgba(34,197,94,.12);
  --amber:#f59e0b; --amber-tint:rgba(245,158,11,.13);
  --red:#f87171; --red-tint:rgba(239,68,68,.13);
  --cyan:#38bdf8; --cyan-tint:rgba(56,189,248,.13);
  --grey:#94a3b8; --grey-tint:rgba(148,163,184,.12);
  --radius:16px; --radius-sm:8px;
  color-scheme:dark;
}
:root[data-theme=light]{
  --bg:#f4f6fb; --side:#ffffff; --head:#ffffff; --card:#ffffff; --card-2:#e9eef6;
  --line:#e2e8f0; --text:#0f172a; --text-2:#334155; --muted:#64748b;
  --blue-tint:rgba(37,99,235,.09); --green:#15803d; --amber:#b45309; --red:#dc2626;
  --cyan:#0369a1; --grey:#64748b;
  color-scheme:light;
}
*{box-sizing:border-box}
html,body{margin:0;height:100%}
body{font:15px/1.5 "DM Sans",system-ui,-apple-system,"Segoe UI",sans-serif;background:var(--bg);
  color:var(--text);display:flex;-webkit-font-smoothing:antialiased}
a{color:var(--blue-hi);text-decoration:none} a:hover{text-decoration:underline}
:focus-visible{outline:2px solid var(--blue-hi);outline-offset:2px;border-radius:6px}
svg.i{width:20px;height:20px;flex:none;stroke:currentColor;fill:none;stroke-width:1.8;
  stroke-linecap:round;stroke-linejoin:round}

/* sidebar */
.side{width:280px;flex:none;background:var(--side);border-right:1px solid var(--line);
  display:flex;flex-direction:column;height:100vh;position:sticky;top:0}
.brand{display:flex;align-items:center;gap:10px;padding:22px 24px;border-bottom:1px solid var(--line)}
.brand b{font-size:24px;font-weight:600;letter-spacing:-.02em}
.brand small{font-size:12px;font-weight:700;letter-spacing:.06em;color:var(--muted)}
.nav{padding:14px 10px;flex:1;overflow-y:auto}
.group{font-size:12px;font-weight:600;letter-spacing:.08em;text-transform:uppercase;
  color:var(--muted);padding:18px 16px 8px}
.item{display:flex;align-items:center;gap:14px;padding:10px 16px;margin:2px 0;border-radius:var(--radius-sm);
  color:var(--text-2);font-size:16px;font-weight:500}
.item:hover{background:var(--card-2);text-decoration:none}
.item.on{background:var(--blue-tint);color:var(--blue-hi)}
.item .new{margin-left:auto;font-size:11px;font-weight:700;letter-spacing:.04em;color:var(--blue-hi);
  background:var(--blue-tint);padding:2px 8px;border-radius:6px}
.side-foot{border-top:1px solid var(--line);padding:10px}
.side-foot button{background:none;border:0;font:inherit;width:100%;cursor:pointer;text-align:left}
:root[data-theme=light] .to-light,:root:not([data-theme=light]) .to-dark{display:none}
.side-foot .who{padding:12px 16px;font-size:13px;color:var(--muted)}

/* main */
.main{flex:1;min-width:0;display:flex;flex-direction:column}
.top{display:flex;align-items:center;gap:16px;padding:34px 42px 22px;flex-wrap:wrap}
.top.band{background:var(--head);border-bottom:1px solid var(--line)}
.top h1{font-size:32px;line-height:1.2;font-weight:700;margin:0;letter-spacing:-.01em}
.top .sub{color:var(--muted);font-size:14px;margin-top:4px}
.top .act{margin-left:auto;display:flex;gap:12px;align-items:center}
.body{padding:8px 42px 48px} .top.band+.body{padding-top:28px}

/* building blocks */
.label{font-size:12px;font-weight:600;letter-spacing:.1em;text-transform:uppercase;color:var(--muted)}
.rule{display:flex;align-items:center;gap:16px;margin:34px 0 16px}
.rule::after{content:"";flex:1;height:1px;background:var(--line)}
.cards{display:grid;gap:20px;grid-template-columns:repeat(auto-fit,minmax(220px,1fr))}
.cards.two{grid-template-columns:repeat(auto-fit,minmax(360px,1fr))}
.card{background:var(--card);border:1px solid var(--line);border-radius:var(--radius);padding:22px 24px}
.card.hero{background:var(--hero);border-color:transparent;color:#fff}
.card.hero .label{color:rgba(255,255,255,.85)}
.card.hero .dash{width:40px;height:3px;background:#fff;border-radius:2px;margin-top:14px}
.stat{font-size:30px;font-weight:700;line-height:1.15;margin-top:8px}
.card.hero .stat{font-size:44px}
.stat.blue{color:var(--blue-hi)} .stat.red{color:var(--red)} .stat.amber{color:var(--amber)}
.note{color:var(--muted);font-size:14px;margin-top:6px} .card.hero .note{color:rgba(255,255,255,.9)}
.btn{display:inline-flex;align-items:center;gap:8px;font:600 15px "DM Sans",system-ui,sans-serif;
  padding:11px 20px;border-radius:var(--radius-sm);border:0;background:var(--blue);color:#fff;cursor:pointer}
.btn:hover{background:var(--blue-hi);text-decoration:none}
.btn.ghost{background:transparent;color:var(--text);border:1px solid var(--line);border-radius:999px}
.btn.ghost:hover{background:var(--card-2)}

/* tabs */
.tabs{display:flex;gap:6px;border-bottom:1px solid var(--line);margin:4px 0 24px;overflow-x:auto}
.tabs a{padding:12px 16px;color:var(--muted);font-weight:500;border-bottom:2px solid transparent;
  white-space:nowrap;display:flex;align-items:center;gap:8px}
.tabs a:hover{color:var(--text);text-decoration:none}
.tabs a.on{color:var(--text);border-bottom-color:var(--blue-hi)}
.count{font-size:12px;font-weight:600;min-width:24px;height:24px;padding:0 7px;border-radius:999px;
  display:inline-grid;place-items:center;background:var(--card-2);color:var(--text-2)}

/* tables */
.table{background:var(--card);border:1px solid var(--line);border-radius:var(--radius);overflow:hidden}
.table .scroll{overflow-x:auto}
table{border-collapse:collapse;width:100%}
th{font-size:14px;font-weight:500;color:var(--muted);text-align:left;padding:16px;
  border-bottom:1px solid var(--line);white-space:nowrap;background:var(--card)}
td{padding:16px;border-bottom:1px solid var(--line);vertical-align:top;color:var(--text)}
tr:last-child td{border-bottom:0}
tr.dim td{background:var(--card-2);color:var(--muted)}
td.code{white-space:nowrap;font-weight:600}
td.num{text-align:right;font-variant-numeric:tabular-nums}
td .m,.m{color:var(--muted);font-size:13px}
td b{font-weight:600}
.empty{padding:56px 16px;text-align:center;color:var(--muted)}

/* badges */
.badge{display:inline-flex;align-items:center;gap:7px;font-size:13px;font-weight:500;line-height:1;
  padding:6px 10px;border-radius:6px;white-space:nowrap;margin:2px 4px 2px 0}
.badge.dot::before{content:"";width:6px;height:6px;border-radius:50%;background:currentColor}
.badge.green{color:var(--green);background:var(--green-tint)}
.badge.amber{color:var(--amber);background:var(--amber-tint)}
.badge.red{color:var(--red);background:var(--red-tint)}
.badge.blue{color:var(--blue-hi);background:var(--blue-tint)}
.badge.cyan{color:var(--cyan);background:var(--cyan-tint)}
.badge.grey{color:var(--grey);background:var(--grey-tint)}

/* forms */
.form{display:flex;flex-wrap:wrap;gap:16px 18px;align-items:flex-end}
.field{display:flex;flex-direction:column;gap:6px;font-size:13px;color:var(--muted);font-weight:500}
.field input,.field select{font:500 15px "DM Sans",system-ui,sans-serif;color:var(--text);
  background:var(--bg);border:1px solid var(--line);border-radius:var(--radius-sm);
  padding:9px 12px;min-height:42px;min-width:150px}
.field input:focus,.field select:focus{border-color:var(--blue-hi);outline:none}
.field textarea{font:500 15px "DM Sans",system-ui,sans-serif;color:var(--text);background:var(--bg);
  border:1px solid var(--line);border-radius:var(--radius-sm);padding:9px 12px;min-height:90px;
  min-width:320px;resize:vertical}
.field textarea:focus{border-color:var(--blue-hi);outline:none}
.field.check{flex-direction:row;align-items:center;gap:8px;min-height:42px}
.field.check input{min-width:0;min-height:0;width:18px;height:18px}
.form .full{flex-basis:100%}
.btn:disabled{opacity:.55;cursor:wait}
.btn.sm{padding:7px 12px;font-size:13px}
.btn.green{background:var(--green);color:#06210f} .btn.green:hover{filter:brightness(1.1)}
.btn.red{background:transparent;color:var(--red);border:1px solid var(--red)}
.btn.red:hover{background:var(--red-tint)}
.row-acts{display:flex;gap:8px;align-items:center;flex-wrap:wrap}
.row-acts input,.row-acts select{font:500 13px "DM Sans",system-ui,sans-serif;color:var(--text);
  background:var(--bg);border:1px solid var(--line);border-radius:var(--radius-sm);padding:6px 8px}

/* joiner pages */
.bar{height:8px;border-radius:999px;background:var(--card-2);overflow:hidden;min-width:120px}
.bar i{display:block;height:100%;background:var(--green);border-radius:999px}
.facts{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:14px 24px;margin:0}
.facts dt{font-size:12px;font-weight:600;letter-spacing:.08em;text-transform:uppercase;color:var(--muted)}
.facts dd{margin:4px 0 0;color:var(--text);font-weight:500;overflow-wrap:anywhere}
.draft{white-space:pre-wrap;background:var(--bg);border:1px solid var(--line);border-radius:var(--radius-sm);
  padding:14px 16px;margin:12px 0;font-size:14px;color:var(--text-2)}
.stack{display:flex;flex-direction:column;gap:20px}
.head-row{display:flex;gap:12px;align-items:flex-start;flex-wrap:wrap}
.head-row .grow{flex:1;min-width:240px}
.flash{border-radius:var(--radius-sm);padding:12px 16px;margin:0 0 20px;font-weight:500}
.flash.ok{background:var(--green-tint);color:var(--green)}
.flash.bad{background:var(--red-tint);color:var(--red)}

@media (max-width:900px){
  body{display:block} .side{width:auto;height:auto;position:static}
  .nav{display:flex;flex-wrap:wrap;padding:8px} .group{display:none} .side-foot{display:none}
  .top{padding:24px 18px 16px} .body{padding:8px 18px 36px} .top h1{font-size:26px}
}
"""

# The theme is applied before first paint so the page does not flash.
THEME_JS = """<script>
(function(){var q=new URLSearchParams(location.search).get('theme');
var t=(q==='light'||q==='dark')?q:localStorage.getItem('theme');if(t)document.documentElement.dataset.theme=t;})();
function toggleTheme(){var r=document.documentElement,l=r.dataset.theme==='light';
r.dataset.theme=l?'dark':'light';localStorage.setItem('theme',r.dataset.theme);}
</script>"""

_ICONS = {
    "list": '<path d="M9 6h11M9 12h11M9 18h11"/><path d="M4 6h.01M4 12h.01M4 18h.01"/>',
    "calendar": '<rect x="3" y="5" width="18" height="16" rx="2"/><path d="M16 3v4M8 3v4M3 10h18"/>',
    "users": '<path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/>'
    '<path d="M22 21v-2a4 4 0 0 0-3-3.87M16 3.13a4 4 0 0 1 0 7.75"/>',
    "code": '<path d="m16 18 6-6-6-6M8 6l-6 6 6 6"/>',
    "theme": '<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4'
    'M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/>',
    "arrow": '<path d="M5 12h14M13 6l6 6-6 6"/>',
    "check": '<path d="M9 11l3 3L22 4"/><path d="M21 12v7a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11"/>',
    "plus": '<path d="M12 5v14M5 12h14"/>',
    "back": '<path d="M19 12H5M11 18l-6-6 6-6"/>',
}


def icon(name: str) -> str:
    return f'<svg class="i" viewBox="0 0 24 24" aria-hidden="true">{_ICONS[name]}</svg>'


# Buttons and forms on the joiner pages call the JSON API (the same routes, checks and
# audit log as everything else) and reload. Values come from data-* attributes, never
# from text put into the script. A cross-site page cannot send these JSON requests.
ACTIONS_JS = """<script>
function showMsg(t,ok){var m=document.getElementById('msg');if(!m){alert(t);return;}
m.textContent=t;m.className='flash '+(ok?'ok':'bad');m.hidden=false;scrollTo({top:0,behavior:'smooth'});}
async function callApi(method,url,body){
 var r=await fetch(url,{method:method,credentials:'same-origin',headers:{'Content-Type':'application/json'},
  body:body===undefined?undefined:JSON.stringify(body)});
 var d=null;try{d=await r.json();}catch(e){}
 if(!r.ok){var t=d&&d.detail;if(Array.isArray(t))t=t.map(function(x){return (x.loc||[]).slice(-1)[0]+': '+x.msg;}).join('; ');
  throw new Error(t||('Error '+r.status));}
 return d;}
function done(text,to){sessionStorage.setItem('flash',text||'Saved');if(to)location.href=to;else location.reload();}
document.addEventListener('click',async function(ev){
 var b=ev.target.closest('[data-call]');if(!b||b.tagName==='FORM')return;ev.preventDefault();
 if(b.dataset.confirm&&!confirm(b.dataset.confirm))return;
 var body=b.dataset.body?JSON.parse(b.dataset.body):undefined;
 if(b.dataset.from){var v=document.getElementById(b.dataset.from).value;
  if(b.dataset.kind==='datetime')v=v?v+':00+05:30':null;body={};body[b.dataset.key]=v;}
 b.disabled=true;
 try{await callApi(b.dataset.method||'POST',b.dataset.call,body);done(b.dataset.done);}
 catch(e){showMsg(e.message,false);b.disabled=false;}});
document.addEventListener('submit',async function(ev){
 var f=ev.target;if(!f.dataset.call)return;ev.preventDefault();var body={};
 for(var i=0;i<f.elements.length;i++){var el=f.elements[i];if(!el.name)continue;
  if(el.type==='checkbox'){body[el.name]=el.checked;continue;}
  if(el.value==='')continue;var v=el.value;
  if(el.dataset.type==='bool')v=v==='true';else if(el.dataset.type==='int')v=parseInt(v,10);
  body[el.name]=v;}
 var btn=f.querySelector('button[type=submit]');btn.disabled=true;
 try{var d=await callApi(f.dataset.method||'POST',f.dataset.call,body);
  var to=f.dataset.next;if(to&&d&&d.joiner)to=to.replace('{id}',d.joiner.id);done(f.dataset.done,to);}
 catch(e){showMsg(e.message,false);btn.disabled=false;}});
addEventListener('DOMContentLoaded',function(){var t=sessionStorage.getItem('flash');
 if(t){sessionStorage.removeItem('flash');showMsg(t,true);}});
</script>"""

# (group, [(key, label, href, icon, tag)])
NAV = [
    (
        "Onboarding",
        [
            ("joiners", "Joiners", "/joiners", "users", ""),
            ("approvals", "Approvals", "/approvals", "check", ""),
            ("preview", "Schedule Preview", "/preview", "calendar", ""),
            ("catalog", "Task Catalog", "/", "list", ""),
        ],
    ),
    ("Developer", [("api", "API Docs", "/docs", "code", "")]),
]


def role_label(role: str) -> str:
    """hr_ai_agent -> HR AI agent, new_joiner -> New joiner."""
    words = role.split("_")
    out = [w.upper() if w in ("hr", "ai", "it", "vts") else w for w in words]
    out[0] = out[0][:1].upper() + out[0][1:]
    return " ".join(out)


def badge(text: str, tone: str = "grey", dot: bool = False) -> str:
    return f'<span class="badge {tone}{" dot" if dot else ""}">{escape(text)}</span>'


def stat_card(label: str, value: object, note: str = "", tone: str = "", hero: bool = False) -> str:
    cls = "card hero" if hero else "card"
    dash = '<div class="dash"></div>' if hero else ""
    note_html = f'<div class="note">{note}</div>' if note else ""
    return (
        f'<div class="{cls}"><div class="label">{escape(label)}</div>'
        f'<div class="stat {tone}">{escape(str(value))}</div>{note_html}{dash}</div>'
    )


def rule(label: str) -> str:
    return f'<div class="rule label">{escape(label)}</div>'


def layout(
    title: str,
    active: str,
    body: str,
    *,
    subtitle: str = "",
    actions: str = "",
    band: bool = False,
    who: str = "Local · no sign-in yet",
    scripts: str = "",
) -> str:
    """A full page: sidebar + title row + body. `body` and `actions` are trusted HTML."""
    nav = []
    for group, items in NAV:
        nav.append(f'<div class="group">{escape(group)}</div>')
        for key, label, href, ic, tag in items:
            on = " on" if key == active else ""
            cur = ' aria-current="page"' if on else ""
            new = f'<span class="new">{escape(tag)}</span>' if tag else ""
            nav.append(f'<a class="item{on}" href="{href}"{cur}>{icon(ic)}{escape(label)}{new}</a>')
    sub = f'<div class="sub">{subtitle}</div>' if subtitle else ""
    act = f'<div class="act">{actions}</div>' if actions else ""
    return f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{escape(title)} · BigStep Onboarding</title>{FONT_LINK}{THEME_JS}
<style>{CSS}</style></head><body>
<aside class="side"><div class="brand"><b>bigstep</b><small>ONBOARDING</small></div>
<nav class="nav" aria-label="Main">{"".join(nav)}</nav>
<div class="side-foot"><button class="item" onclick="toggleTheme()">{icon("theme")}<span class="to-light">Light Mode</span><span class="to-dark">Dark Mode</span></button>
<div class="who">{escape(who)}</div></div></aside>
<div class="main"><header class="top{" band" if band else ""}"><div><h1>{escape(title)}</h1>{sub}</div>{act}</header>
<main class="body">{body}</main></div>{scripts}</body></html>"""
