from __future__ import annotations

from html import escape


STYLE = """
:root{color-scheme:light dark;font-family:Inter,system-ui,sans-serif;--bg:#0d1117;--panel:#161b22;--line:#30363d;--text:#e6edf3;--muted:#8b949e;--accent:#58a6ff;--ok:#3fb950;--warn:#d29922}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text)}a{color:var(--accent)}nav{position:sticky;top:0;padding:1rem 2rem;background:#010409;border-bottom:1px solid var(--line);display:flex;gap:1.25rem;align-items:center}nav strong{margin-right:auto}main{max-width:1050px;margin:0 auto;padding:2rem}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:1rem}.card{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:1rem;margin-bottom:1rem}.muted{color:var(--muted)}.badge{display:inline-block;border:1px solid var(--line);border-radius:99px;padding:.2rem .55rem;font-size:.8rem}.ok{color:var(--ok)}.warn{color:var(--warn)}input,select,textarea,button{font:inherit;padding:.65rem;border-radius:8px;border:1px solid var(--line)}input,select,textarea{background:var(--bg);color:var(--text);width:100%;margin:.25rem 0 1rem}textarea{min-height:7rem;resize:vertical}button{background:#238636;color:white;cursor:pointer}button:disabled{opacity:.6;cursor:wait}blockquote{border-left:3px solid var(--accent);padding-left:1rem;margin-left:0}.claim{border-top:1px solid var(--line);padding-top:1rem;margin-top:1rem}.activity{font-family:ui-monospace,monospace;font-size:.9rem}.cols{display:grid;grid-template-columns:2fr 1fr;gap:1rem}@media(max-width:760px){.cols{grid-template-columns:1fr}nav{padding:1rem}main{padding:1rem}}
"""


def shell(title: str, body: str) -> str:
    return f"""<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{escape(title)} · Verified Literature RAG</title><style>{STYLE}</style></head><body><nav><strong>Verified Literature RAG</strong><a href="/ask">Ask</a><a href="/upload">Upload</a><a href="/library">Library</a><a href="/api/health">Health</a></nav><main>{body}</main></body></html>"""


def ask_view(papers: list[dict[str, object]]) -> str:
    options = "".join(
        f"<option value='{escape(str(paper['paper_id']))}'>{escape(str(paper['title']))}</option>"
        for paper in papers
    )
    disabled = "" if options else " disabled"
    empty = (
        ""
        if options
        else "<p class='warn'>No active paper is available yet. Upload and activate one first.</p>"
    )
    body = f"""
    <h1>Ask one verified paper</h1>
    <p class="muted">This trial searches only the selected paper's active, verified claims. Every factual answer statement must link to exact stored evidence; insufficient evidence produces an abstention.</p>
    {empty}
    <section class="card"><form id="ask-form"><label>Active paper<select required name="paper"{disabled}>{options}</select></label><label>Question<textarea required minlength="3" name="question" placeholder="What accuracy was reported?"></textarea></label><button{disabled}>Retrieve and answer</button></form></section>
    <section id="answer" class="card" hidden></section>
    <script>
    const form=document.querySelector('#ask-form'),panel=document.querySelector('#answer');
    form.addEventListener('submit',async(e)=>{{
      e.preventDefault();const button=form.querySelector('button');button.disabled=true;button.textContent='Checking evidence…';panel.hidden=false;panel.innerHTML='<p class="muted">Searching the active verified claim ledger…</p>';
      const payload={{paper:form.paper.value,question:form.question.value}};
      try{{
        const response=await fetch('/api/ask',{{method:'POST',headers:{{'content-type':'application/json'}},body:JSON.stringify(payload)}});const data=await response.json();
        if(!response.ok)throw new Error(data.detail?.message||data.detail||'Answer failed');
        const citations=(data.answer_claims||[]).map(item=>`<div class="claim"><p>${{escapeHtml(item.statement)}}</p>${{item.citations.map(c=>`<a href="/evidence/${{encodeURIComponent(c.span_id)}}">Evidence ${{escapeHtml(c.span_id)}}</a>`).join(' · ')}}</div>`).join('');
        panel.innerHTML=`<span class="badge ${{data.abstained?'warn':'ok'}}">${{data.abstained?'abstained':'grounded trial answer'}}</span><h2>Answer</h2><p>${{escapeHtml(data.answer_text||'')}}</p>${{citations}}<p class="muted">One-paper boundary · ${{escapeHtml(data.query_run_id)}} · reviewer not yet run</p>`;
      }}catch(error){{panel.innerHTML=`<span class="badge warn">error</span><p>${{escapeHtml(error.message)}}</p>`;}}
      finally{{button.disabled=false;button.textContent='Retrieve and answer';}}
    }});
    function escapeHtml(value){{const element=document.createElement('div');element.textContent=String(value);return element.innerHTML;}}
    </script>
    """
    return shell("Ask", body)


def upload_view(runs: list[dict[str, object]]) -> str:
    activity = "".join(
        f"<div class='card activity'><b>{escape(str(run['status']))}</b> · "
        f"{escape(str(run['current_step'] or 'complete'))}<br>"
        f"<span class='muted'>{escape(str(run['run_id']))}</span>"
        + (
            f"<p class='warn'>{escape(str(run['error_message']))}</p>"
            if run.get("error_message")
            else ""
        )
        + "</div>"
        for run in runs
    ) or "<p class='muted'>No ingestion runs yet.</p>"
    body = f"""
    <h1>Upload papers</h1><p class="muted">PDFs are validated, hashed, durably queued, parsed, extracted, verified, and atomically activated.</p>
    <div class="cols"><section class="card"><form id="upload-form"><label>PDF<input required type="file" name="file" accept="application/pdf"></label><label>Title (optional)<input name="title"></label><label>Authors as JSON array<input name="authors_json" value="[]"></label><label>DOI (optional)<input name="doi"></label><button>Validate and queue</button></form><pre id="upload-result" class="muted"></pre></section><section><h2>Activity</h2>{activity}</section></div>
    <script>document.querySelector('#upload-form').addEventListener('submit',async(e)=>{{e.preventDefault();const out=document.querySelector('#upload-result');out.textContent='Uploading…';const r=await fetch('/api/uploads',{{method:'POST',body:new FormData(e.target)}});const data=await r.json();out.textContent=JSON.stringify(data,null,2);if(r.ok)setTimeout(()=>location.reload(),700);}});setTimeout(()=>location.reload(),5000);</script>
    """
    return shell("Upload", body)


def library_view(papers: list[dict[str, object]]) -> str:
    cards = "".join(
        f"<article class='card'><span class='badge {('ok' if p['status']=='active' else 'warn')}'>{escape(str(p['status']))}</span><h2><a href='/library/{escape(str(p['paper_id']))}'>{escape(str(p['title']))}</a></h2><p class='muted'>{escape(str(p.get('doi') or 'No DOI'))}</p><small>{escape(str(p['paper_id']))}</small></article>"
        for p in papers
    ) or "<p class='muted'>No papers registered.</p>"
    return shell("Library", f"<h1>Library</h1><div class='grid'>{cards}</div>")


def paper_view(result: dict[str, object]) -> str:
    paper = result["paper"]
    extraction = result["extraction"] or {}
    grouped: dict[str, list[dict[str, object]]] = {}
    for claim in result["claims"]:
        grouped.setdefault(str(claim["claim_kind"]), []).append(claim)
    sections = ""
    for kind, claims in grouped.items():
        items = ""
        for claim in claims:
            evidence = "".join(
                f"<p><a href='/evidence/{escape(str(span['span_id']))}'>Evidence · p.{span['page_start']}</a> — {escape(str(span['quote_text']))}</p>"
                for span in claim["evidence"]
            )
            items += f"<div class='claim'><span class='badge ok'>{escape(str(claim['verification_status']))}</span><p>{escape(str(claim['claim_text']))}</p><p class='muted'>Hedges: {escape(str(claim['hedges'] or 'none recorded'))}</p>{evidence}</div>"
        sections += f"<section class='card'><h2>{escape(kind.replace('_',' ').title())}</h2>{items}</section>"
    summary = escape(str(extraction.get("navigation_summary") or "No navigation summary"))
    body = f"<h1>{escape(str(paper['title']))}</h1><p class='muted'>{escape(', '.join(paper['authors']))}</p><div class='card'><span class='badge warn'>Not evidence</span><h2>Navigation summary</h2><p>{summary}</p></div>{sections}"
    return shell(str(paper["title"]), body)


def evidence_view(item: dict[str, object]) -> str:
    boxes = escape(str(item["bbox"]))
    pdf_url = f"/library/{escape(str(item['paper_id']))}/pdf#page={int(item['page_start'])}"
    body = f"""
    <p><a href="/library/{escape(str(item['paper_id']))}">← {escape(str(item['title']))}</a></p><h1>Evidence inspector</h1>
    <div class="card"><span class="badge ok">{escape(str(item['verification_status']))}</span><h2>Curated claim</h2><p>{escape(str(item['claim_text']))}</p><h2>Verbatim evidence</h2><blockquote>{escape(str(item['quote_text']))}</blockquote><p>Page {item['page_start']} · {escape(str(item.get('section') or 'unsectioned'))} · {escape(str(item['source_kind']))}</p><p class="muted">Source coordinates: {boxes}</p><p><a href="{pdf_url}" target="_blank">Open the original PDF at this page</a></p></div>
    <div class="card"><h2>Provenance</h2><p>Claim: <code>{escape(str(item['claim_id']))}</code><br>Span: <code>{escape(str(item['span_id']))}</code><br>Extraction: <code>{escape(str(item['extraction_id']))}</code><br>Parse: <code>{escape(str(item['parse_id']))}</code><br>Config: <code>{escape(str(item['model_config_version']))}</code></p></div>
    """
    return shell("Evidence", body)
