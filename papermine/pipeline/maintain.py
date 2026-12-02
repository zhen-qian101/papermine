"""Knowledge-base maintenance: theme consolidation, vault rebuild, HTML export.

The SQLite store is the source of truth; the Obsidian vault and the HTML graph
are projections of it. :func:`rebuild_vault` regenerates every generated note
from the DB (user text below a note's end marker is preserved, and only
papermine-generated files are ever pruned).

Theme consolidation keeps each edge's original label (``edges.raw_theme``) and
maps labels to canonical themes in a single step. Incremental runs only send
NEW labels to the LLM, to be placed onto the existing canonical set; ``full``
re-groups every raw label from scratch.
"""

from __future__ import annotations

import base64
import hashlib
import json
from collections import defaultdict
from pathlib import Path
from typing import Callable, Optional

from .. import config
from ..llm import ollama, prompts
from ..store import db, vault


def _log(msg: str, cb: Optional[Callable[[str], None]]):
    if cb:
        cb(msg)


def _authors(row) -> list:
    try:
        v = json.loads(row["authors"] or "[]")
        return v if isinstance(v, list) else []
    except (TypeError, ValueError):
        return []


def _assign_slugs(conn, papers: dict) -> dict[str, str]:
    """paper id -> unique note slug. Rows sharing a note_path (pre-v0.3 slug
    collisions) get an id suffix, persisted via set_note_path."""
    slugs: dict[str, str] = {}
    used: set[str] = set()
    for pid in sorted(papers, key=lambda p: (papers[p]["added_at"] or "", p)):
        row = papers[pid]
        np = row["note_path"]
        slug = Path(np).stem if np else vault._slugify(row["title"])
        if slug in used:
            slug = f"{slug}-{pid.lower()}"
            db.set_note_path(conn, pid, f"papers/{slug}.md")
        elif not np:
            db.set_note_path(conn, pid, f"papers/{slug}.md")
        used.add(slug)
        slugs[pid] = slug
    return slugs


def rebuild_vault(conn, *, log=None) -> dict:
    """Regenerate every paper note + theme hub from the DB. Returns counts."""
    papers = {r["id"]: r for r in db.all_papers(conn)}
    slugs = _assign_slugs(conn, papers)
    edges = db.builds_on_edges(conn)
    out_by_src = defaultdict(list)
    theme_members: dict[str, set] = defaultdict(set)
    for e in edges:
        out_by_src[e["src"]].append(e)
        if e["theme"] and e["src"] in papers and e["dst"] in papers:
            theme_members[e["theme"]].add(e["src"])
            theme_members[e["theme"]].add(e["dst"])

    for pid, row in papers.items():
        related, themes = [], []
        for e in out_by_src.get(pid, []):
            dst = papers.get(e["dst"])
            if not dst:
                continue
            theme = e["theme"] or None   # theme-less cross-links: no hub, no tag
            related.append({"slug": slugs[dst["id"]], "title": dst["title"],
                            "theme": theme, "reason": e["note"] or ""})
            if theme and theme not in themes:
                themes.append(theme)
        pdf = row["pdf_path"] if row["pdf_path"] and Path(row["pdf_path"]).exists() else None
        vault.write_paper_note(
            slug=slugs[pid], title=row["title"], year=row["year"], authors=_authors(row),
            venue=row["venue"], doi=row["doi"], openalex_id=row["id"],
            cited_by=row["cited_by"] or 0, depth=row["depth"] or 0, pdf_path=pdf,
            contribution=row["contribution"] or "", dataset=row["dataset"] or "",
            methods=row["methods"] or "", summary=row["summary"] or "",
            themes=themes, related=related,
        )

    hubs: dict[str, tuple[str, set]] = {}   # hub slug -> (label, member ids)
    for theme in sorted(theme_members):
        label, members = hubs.setdefault(vault.theme_slug(theme), (theme, set()))
        members.update(theme_members[theme])
    for label, members in hubs.values():
        vault.write_theme_note(label, [(slugs[p], papers[p]["title"]) for p in members])
    hub_slugs = set(hubs)
    removed_hubs = vault.clear_theme_hubs(keep=hub_slugs)
    pruned = vault.prune_papers(set(slugs.values()))
    _log(f"Vault rebuilt: {len(papers)} papers, {len(theme_members)} themes"
         + (f", {pruned} orphan note(s) pruned" if pruned else "")
         + (f", {removed_hubs} stale hub(s) removed" if removed_hubs else ""), log)
    return {"papers": len(papers), "themes": len(theme_members), "pruned": pruned}


def _plan_mapping(conn, *, full: bool, log=None) -> Optional[dict[str, str]]:
    """Ask the LLM for a label mapping (reads only; no write transaction)."""
    if full:
        labels = db.theme_labels(conn, raw=True)
        if len(labels) < 2:
            return {t: t for t in labels}
        _log(f"Re-grouping all {len(labels)} raw theme labels...", log)
        return prompts.canonicalize_themes(labels)
    canonical = db.theme_labels(conn, consolidated=True)
    new = [t for t in db.theme_labels(conn, consolidated=False) if t not in canonical]
    if not new:
        return {}
    if not canonical:
        if len(new) < 2:
            return {t: t for t in new}
        _log(f"Consolidating {len(new)} theme labels...", log)
        return prompts.canonicalize_themes(new)
    _log(f"Placing {len(new)} new theme label(s) onto {len(canonical)} existing themes...", log)
    return prompts.assign_themes(new, canonical)


def consolidate_themes(*, full: bool = False, use_llm: bool = True, log=None) -> dict:
    """Map new theme labels onto canonical themes, then rebuild the vault.

    LLM failures are logged and skipped — the vault is ALWAYS rebuilt. With
    ``use_llm=False`` only the vault is rebuilt. Returns
    {before, after, remapped} where counts come from the DB.
    """
    with db.session() as conn:
        before = db.count_themes(conn)
        stats = {"before": before, "after": before, "remapped": 0}
        if use_llm:
            try:
                mapping = _plan_mapping(conn, full=full, log=log)
                if mapping is not None:
                    stats["remapped"] = db.apply_theme_mapping(conn, mapping, full=full)
                    conn.commit()
            except (ollama.OllamaError, ValueError) as e:
                conn.rollback()
                _log(f"Theme consolidation skipped ({e}); rebuilding the vault anyway.", log)
        stats["after"] = db.count_themes(conn)
        if use_llm and stats["remapped"]:
            _log(f"  {before} -> {stats['after']} themes "
                 f"({stats['remapped']} edge label(s) remapped)", log)
        rebuild_vault(conn, log=log)
    return stats


# ----------------------------------------------------------------------------- HTML export
def json_for_script(obj) -> str:
    """JSON that is safe to embed inside an HTML <script> element.

    ``<``, ``>``, ``&`` and U+2028/2029 only occur inside JSON strings, so
    escaping them as \\uXXXX keeps the value identical while making
    ``</script>`` / ``<!--`` break-outs impossible.
    """
    s = json.dumps(obj, ensure_ascii=False)
    return (s.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
             .replace("\u2028", "\\u2028").replace("\u2029", "\\u2029"))


def export_html(out_path: Optional[Path] = None, *, log=None) -> Path:
    """Write a single self-contained interactive graph to HTML (no internet needed).

    Nodes = papers (colored by depth, sized by citations), edges = builds-on
    relations. Click a node to read its summary. Data is embedded with
    script-safe JSON and the page carries a hash-based Content-Security-Policy.
    """
    out_path = Path(out_path) if out_path else (config.CFG.storage_root / "graph.html")
    with db.session() as conn:
        papers = db.all_papers(conn)
        edges = db.builds_on_edges(conn)

    nodes = []
    for r in papers:
        nodes.append({
            "id": r["id"],
            "title": r["title"],
            "year": r["year"],
            "depth": r["depth"] or 0,
            "cited": r["cited_by"] or 0,
            "contribution": (r["contribution"] or "")[:1200],
            "dataset": (r["dataset"] or "")[:600],
            "methods": (r["methods"] or "")[:1200],
        })
    ids = {r["id"] for r in papers}
    links = [{"source": e["src"], "target": e["dst"], "theme": e["theme"] or ""}
             for e in edges if e["src"] in ids and e["dst"] in ids]

    script = _SCRIPT.replace("__DATA__", json_for_script({"nodes": nodes, "links": links}))
    digest = base64.b64encode(hashlib.sha256(script.encode("utf-8")).digest()).decode()
    csp = (f"default-src 'none'; script-src 'sha256-{digest}'; "
           "style-src 'unsafe-inline'; img-src data:; base-uri 'none'; form-action 'none'")
    html = (_HTML_HEAD.replace("__CSP__", csp) + "<script>" + script + "</script></body></html>\n")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(html, encoding="utf-8")
    _log(f"Wrote graph: {out_path} ({len(nodes)} nodes, {len(links)} edges)", log)
    return out_path


_HTML_HEAD = r"""<!doctype html>
<html><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="__CSP__">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>papermine graph</title>
<style>
  html,body{margin:0;height:100%;background:#14161a;color:#e8e8e8;font:14px/1.5 system-ui,sans-serif;overflow:hidden}
  #c{display:block;cursor:grab}
  #side{position:fixed;top:0;right:0;width:360px;max-width:80vw;height:100%;
    background:#1c1f26;border-left:1px solid #2c313c;padding:18px;box-sizing:border-box;
    overflow:auto;transform:translateX(100%);transition:.2s}
  #side.open{transform:none}
  #side h2{font-size:16px;margin:.2em 0}
  #side .sec{color:#8ab4ff;font-weight:600;margin-top:12px}
  #legend{position:fixed;left:12px;bottom:12px;background:#1c1f26cc;padding:8px 12px;border-radius:8px;font-size:12px}
  #legend b{display:inline-block;width:10px;height:10px;border-radius:50%;margin-right:5px}
  #hint{position:fixed;left:12px;top:12px;color:#7a828f;font-size:12px}
  .close{float:right;cursor:pointer;color:#7a828f}
</style></head>
<body>
<canvas id="c"></canvas>
<div id="hint">drag = pan · scroll = zoom · drag node = move · click node = details</div>
<div id="legend"></div>
<div id="side"><span class="close" id="close">✕ close</span>
<div id="sidebody"></div></div>
"""

_SCRIPT = r"""
const DATA = __DATA__;
const cv = document.getElementById('c'), ctx = cv.getContext('2d');
document.getElementById('close').addEventListener('click',()=>document.getElementById('side').classList.remove('open'));
let W,H; function resize(){W=cv.width=innerWidth*devicePixelRatio;H=cv.height=innerHeight*devicePixelRatio;
  cv.style.width=innerWidth+'px';cv.style.height=innerHeight+'px';} resize(); addEventListener('resize',resize);
const DEPTHC = ['#ff5d6c','#ffb454','#5ad19a','#8ab4ff','#c58af9','#7a828f'];
function col(d){return DEPTHC[Math.min(d,DEPTHC.length-1)];}
const nodes = DATA.nodes, links = DATA.links;
const byId = {}; nodes.forEach((n,i)=>{n.x=(Math.random()-.5)*800;n.y=(Math.random()-.5)*800;n.vx=0;n.vy=0;n.i=i;byId[n.id]=n;});
links.forEach(l=>{l.s=byId[l.source];l.t=byId[l.target];});
const L = links.filter(l=>l.s&&l.t);
const depths=[...new Set(nodes.map(n=>Number(n.depth)||0))].sort((a,b)=>a-b);
document.getElementById('legend').innerHTML = depths.map(d=>`<span><b style="background:${col(d)}"></b>depth ${d}</span>`).join('&nbsp;&nbsp;');
let cam={x:0,y:0,z:1};
function sim(){
  for(let a=0;a<nodes.length;a++){const n=nodes[a];
    for(let b=a+1;b<nodes.length;b++){const m=nodes[b];let dx=n.x-m.x,dy=n.y-m.y,d2=dx*dx+dy*dy+.01;
      let f=1400/d2;let d=Math.sqrt(d2);let fx=f*dx/d,fy=f*dy/d;n.vx+=fx;n.vy+=fy;m.vx-=fx;m.vy-=fy;}}
  L.forEach(l=>{let dx=l.t.x-l.s.x,dy=l.t.y-l.s.y,d=Math.sqrt(dx*dx+dy*dy)+.01;let f=(d-90)*0.02;
    let fx=f*dx/d,fy=f*dy/d;l.s.vx+=fx;l.s.vy+=fy;l.t.vx-=fx;l.t.vy-=fy;});
  nodes.forEach(n=>{n.vx+=-n.x*0.002;n.vy+=-n.y*0.002;if(n===drag)return;
    n.x+=n.vx*=.85;n.y+=n.vy*=.85;});
}
function rad(n){return 5+Math.min(12,Math.log10((n.cited||0)+10)*3);}
function draw(){
  ctx.setTransform(1,0,0,1,0,0);ctx.clearRect(0,0,W,H);
  ctx.setTransform(cam.z*devicePixelRatio,0,0,cam.z*devicePixelRatio,W/2+cam.x*devicePixelRatio,H/2+cam.y*devicePixelRatio);
  ctx.lineWidth=.6;ctx.strokeStyle='#3a4150';
  L.forEach(l=>{ctx.beginPath();ctx.moveTo(l.s.x,l.s.y);ctx.lineTo(l.t.x,l.t.y);ctx.stroke();});
  nodes.forEach(n=>{ctx.beginPath();ctx.arc(n.x,n.y,rad(n),0,7);ctx.fillStyle=col(n.depth);ctx.fill();
    if(cam.z>0.7){ctx.fillStyle='#cfd3da';ctx.font='7px sans-serif';
      ctx.fillText((n.title||'').slice(0,28),n.x+rad(n)+2,n.y+3);}});
}
let drag=null,pan=false,px,py;
function world(e){return {x:(e.clientX-innerWidth/2-cam.x)/cam.z,y:(e.clientY-innerHeight/2-cam.y)/cam.z};}
function hit(e){const w=world(e);let best=null,bd=1e9;nodes.forEach(n=>{let dx=n.x-w.x,dy=n.y-w.y,d=dx*dx+dy*dy;
  if(d<bd&&d<Math.pow(rad(n)+4,2)){bd=d;best=n;}});return best;}
cv.addEventListener('mousedown',e=>{const n=hit(e);if(n){drag=n;}else{pan=true;px=e.clientX;py=e.clientY;cv.style.cursor='grabbing';}});
addEventListener('mousemove',e=>{if(drag){const w=world(e);drag.x=w.x;drag.y=w.y;drag.vx=drag.vy=0;}
  else if(pan){cam.x+=e.clientX-px;cam.y+=e.clientY-py;px=e.clientX;py=e.clientY;}});
addEventListener('mouseup',()=>{drag=null;pan=false;cv.style.cursor='grab';});
cv.addEventListener('click',e=>{const n=hit(e);if(n)show(n);});
cv.addEventListener('wheel',e=>{e.preventDefault();const f=Math.exp(-e.deltaY*0.001);cam.z=Math.max(.15,Math.min(4,cam.z*f));},{passive:false});
function esc(s){return String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));}
function show(n){document.getElementById('sidebody').innerHTML=
  `<h2>${esc(n.title)}</h2><div style="color:#7a828f">${esc(n.year)} · depth ${esc(n.depth)} · ${esc(n.cited)} citations</div>`+
  `<div class="sec">Contribution</div>${esc(n.contribution)||'—'}`+
  `<div class="sec">Dataset</div>${esc(n.dataset)||'—'}`+
  `<div class="sec">Methods</div>${esc(n.methods)||'—'}`;
  document.getElementById('side').classList.add('open');}
(function loop(){sim();draw();requestAnimationFrame(loop);})();
"""
