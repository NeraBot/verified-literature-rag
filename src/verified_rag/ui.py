from __future__ import annotations

import json
from html import escape


STYLE = """
:root{color-scheme:light dark;font-family:Inter,system-ui,sans-serif;--bg:#0d1117;--panel:#161b22;--line:#30363d;--text:#e6edf3;--muted:#8b949e;--accent:#58a6ff;--ok:#3fb950;--warn:#d29922;--danger:#f85149}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text)}a{color:var(--accent)}nav{position:sticky;top:0;z-index:10;padding:1rem 2rem;background:#010409;border-bottom:1px solid var(--line);display:flex;gap:1.25rem;align-items:center}nav strong{margin-right:auto}main{max-width:1050px;margin:0 auto;padding:2rem}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:1rem}.card{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:1rem;margin-bottom:1rem}.muted{color:var(--muted)}.badge{display:inline-block;border:1px solid var(--line);border-radius:99px;padding:.2rem .55rem;font-size:.8rem}.ok{color:var(--ok)}.warn{color:var(--warn)}.error{color:var(--danger)}input,select,textarea,button{font:inherit;padding:.65rem;border-radius:8px;border:1px solid var(--line)}input,select,textarea{background:var(--bg);color:var(--text);width:100%;margin:.25rem 0 1rem}textarea{min-height:7rem;resize:vertical}button{background:#238636;color:white;cursor:pointer}button.secondary{background:#21262d}button.danger-button{background:#8e1519}button:disabled{opacity:.6;cursor:wait}blockquote{border-left:3px solid var(--accent);padding-left:1rem;margin-left:0}.claim{border-top:1px solid var(--line);padding-top:1rem;margin-top:1rem}.activity{font-family:ui-monospace,monospace;font-size:.9rem}.cols{display:grid;grid-template-columns:2fr 1fr;gap:1rem}.file-summary{margin:-.5rem 0 1rem}.status-panel{border-left:4px solid var(--accent)}.status-panel.success{border-left-color:var(--ok)}.status-panel.failure{border-left-color:var(--danger)}.progress-track{height:.65rem;background:#21262d;border-radius:99px;overflow:hidden;margin:.75rem 0}.progress-bar{height:100%;width:0;background:var(--accent);transition:width .2s}.status-actions{display:flex;gap:.75rem;flex-wrap:wrap;align-items:center;margin-top:1rem}.activity.current{border-color:var(--accent)}.help-item{border-top:1px solid var(--line);padding-top:.75rem;margin-top:.75rem}.pdf-page{display:block;width:100%;height:auto;background:white;border:1px solid var(--line);border-radius:8px}.back-button{display:inline-block;padding:.55rem .8rem;border:1px solid var(--line);border-radius:8px;background:#21262d;text-decoration:none}.reason-options{display:grid;gap:.55rem;margin:.5rem 0 1rem}.reason-option{display:flex;gap:.6rem;align-items:flex-start}.reason-option input{width:auto;margin:.2rem 0 0}.reason-option span{line-height:1.35}.other-reason-details[hidden]{display:none}.inline-evidence{margin:.75rem 0;border:1px solid var(--line);border-radius:8px;background:var(--bg)}.inline-evidence summary{cursor:pointer;padding:.75rem;color:var(--accent);font-weight:600}.inline-evidence[open] summary{border-bottom:1px solid var(--line)}.inline-evidence-content{padding:.75rem}.inline-evidence-content blockquote{margin-top:.5rem}@media(max-width:760px){.cols{grid-template-columns:1fr}nav{padding:1rem;gap:.75rem;overflow-x:auto}main{padding:1rem}}
"""


def shell(title: str, body: str) -> str:
    return f"""<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{escape(title)} · Verified Literature RAG</title><style>{STYLE}</style></head><body><nav><strong>Verified Literature RAG</strong><a href="/ask">Ask</a><a href="/upload">Upload</a><a href="/library">Library</a><a href="/review">Review</a><a href="/archive">Archive</a><a href="/help">Help</a><a href="/api/health">Health</a></nav><main>{body}</main></body></html>"""


def review_reason_fields(prompt: str, options: tuple[str, ...]) -> str:
    choices = "".join(
        '<label class="reason-option"><input type="checkbox" name="reason_choice" '
        f'value="{escape(option)}"><span>{escape(option)}</span></label>'
        for option in options
    )
    return f"""
    <fieldset class="reason-fields">
      <legend>{escape(prompt)}</legend>
      <p class="muted">Choose one or more. A written explanation is only needed for Other.</p>
      <div class="reason-options">{choices}
        <label class="reason-option"><input class="other-reason-toggle" type="checkbox" name="reason_choice" value="Other"><span>Other</span></label>
      </div>
      <div class="other-reason-details" hidden>
        <label>Other reason
          <textarea minlength="5" maxlength="2000" name="reason_other" placeholder="Add a short explanation."></textarea>
        </label>
      </div>
      <input type="hidden" name="reason">
    </fieldset>
    """


REASON_CONTROLS_SCRIPT = """
function prepareReason(form) {
  const result=form.closest('.review-item,.archive-item').querySelector('.review-result');
  const selected=[...form.querySelectorAll('input[name="reason_choice"]:checked')];
  if(!selected.length){result.innerHTML='<p class="error">Choose at least one reason.</p>';return false;}
  const other=selected.some(item=>item.value==='Other');
  const details=form.querySelector('[name="reason_other"]').value.trim();
  if(other&&details.length<5){result.innerHTML='<p class="error">Add a short explanation for Other.</p>';form.querySelector('[name="reason_other"]').focus();return false;}
  const reasons=selected.filter(item=>item.value!=='Other').map(item=>item.value);
  if(other)reasons.push(`Other: ${details}`);
  form.querySelector('input[name="reason"]').value=reasons.join('; ');
  result.innerHTML='';
  return true;
}
document.querySelectorAll('.reason-fields').forEach(fields=>{
  const toggle=fields.querySelector('.other-reason-toggle'),details=fields.querySelector('.other-reason-details'),textarea=fields.querySelector('[name="reason_other"]');
  toggle.addEventListener('change',()=>{details.hidden=!toggle.checked;if(toggle.checked)textarea.focus();});
});
"""


def ask_view(papers: list[dict[str, object]]) -> str:
    paper_options = "".join(
        f"<option value='{escape(str(paper['paper_id']))}'>{escape(str(paper['title']))}</option>"
        for paper in papers
    )
    corpus_option = (
        "<option value='__corpus__'>All active papers (multi-paper)</option>"
        if len(papers) >= 2
        else ""
    )
    options = corpus_option + paper_options
    disabled = "" if options else " disabled"
    empty = (
        ""
        if options
        else "<p class='warn'>No active paper is available yet. Upload and activate one first.</p>"
    )
    guides = {
        str(paper["paper_id"]): paper.get("question_guide", {}) for paper in papers
    }
    if corpus_option:
        guides["__corpus__"] = {
            "available_topics": [
                "cross-paper methods",
                "results and comparisons",
                "areas of agreement or difference",
            ],
            "pending_review_topics": [],
            "suggested_questions": [
                "What approaches do these papers use?",
                "What findings are shared across these papers?",
                "How do the papers differ?",
            ],
        }
    guides_json = json.dumps(guides, ensure_ascii=False).replace("</", "<\\/")
    body = f"""
    <h1>Ask verified papers</h1>
    <p class="muted">Ask in ordinary language. Choose one paper or search across all active papers. Every factual answer must link to an exact stored evidence span.</p>
    {empty}
    <section class="card"><form id="ask-form"><label>Search scope<select required name="paper"{disabled}>{options}</select></label><div id="question-guide"></div><label>Question<textarea required minlength="3" name="question" placeholder="What approaches did the papers use?"></textarea></label><button id="ask-submit"{disabled}>Retrieve and answer</button></form></section>
    <section id="answer" class="card" hidden></section>
    <script>
    const form=document.querySelector('#ask-form'),panel=document.querySelector('#answer'),guidePanel=document.querySelector('#question-guide'),guides={guides_json};
    function renderGuide(guide){{const questions=guide?.suggested_questions||[],topics=guide?.available_topics||[],pending=guide?.pending_review_topics||[];guidePanel.innerHTML=`<p><strong>Available topics:</strong> ${{escapeHtml(topics.join(', ')||'none yet')}}</p>${{pending.length?`<p class="muted">Pending review: ${{escapeHtml(pending.join(', '))}}</p>`:''}}<div class="status-actions">${{questions.map(question=>`<button type="button" class="secondary suggestion">${{escapeHtml(question)}}</button>`).join('')}}</div>`;guidePanel.querySelectorAll('.suggestion').forEach(button=>button.addEventListener('click',()=>{{form.question.value=button.textContent;form.question.focus();}}));}}
    form.paper.addEventListener('change',()=>renderGuide(guides[form.paper.value]));renderGuide(guides[form.paper.value]);
    form.addEventListener('submit',async(e)=>{{
      e.preventDefault();const button=form.querySelector('#ask-submit');button.disabled=true;button.textContent='Checking evidence…';panel.hidden=false;panel.innerHTML='<p class="muted">Searching the active verified claim ledger…</p>';
      const corpusMode=form.paper.value==='__corpus__',payload=corpusMode?{{question:form.question.value}}:{{paper:form.paper.value,question:form.question.value}},endpoint=corpusMode?'/api/ask/corpus':'/api/ask';
      try{{
        const response=await fetch(endpoint,{{method:'POST',headers:{{'content-type':'application/json'}},body:JSON.stringify(payload)}});const data=await response.json();
        if(!response.ok)throw new Error(data.detail?.message||data.detail||'Answer failed');
        const citations=(data.answer_claims||[]).map(item=>`<div class="claim"><p>${{escapeHtml(item.statement)}}</p>${{item.citations.map(c=>`<details class="inline-evidence" data-span-id="${{escapeHtml(c.span_id)}}"><summary>Show evidence</summary><div class="inline-evidence-content" role="status"><p class="muted">Open this section to load the exact source quote.</p></div></details>`).join('')}}</div>`).join('');
        const suggestions=(data.suggested_questions||[]).map(question=>`<button type="button" class="secondary answer-suggestion">${{escapeHtml(question)}}</button>`).join('');
        panel.innerHTML=`<span class="badge ${{data.abstained?'warn':'ok'}}">${{data.abstained?'no matching verified evidence':'grounded trial answer'}}</span><h2>Answer</h2><p>${{escapeHtml(data.answer_text||'')}}</p>${{citations}}${{data.abstained&&suggestions?`<h3>Try asking</h3><div class="status-actions">${{suggestions}}</div>`:''}}<p class="muted">One-paper boundary · ${{escapeHtml(data.query_run_id)}} · reviewer not yet run</p>`;
        if(corpusMode){{const meta=panel.querySelector('p.muted:last-of-type');if(meta)meta.textContent=`${{(data.papers||[]).length}} selected papers · ${{data.query_run_id}} · reviewer not yet run`;}}
        panel.querySelectorAll('.answer-suggestion').forEach(button=>button.addEventListener('click',()=>{{form.question.value=button.textContent;form.requestSubmit();}}));
        panel.querySelectorAll('.inline-evidence').forEach(details=>details.addEventListener('toggle',async()=>{{
          if(!details.open||details.dataset.loaded)return;details.dataset.loaded='loading';const content=details.querySelector('.inline-evidence-content');content.innerHTML='<p class="muted">Loading exact evidence…</p>';
          try{{const evidenceResponse=await fetch(`/api/evidence/${{encodeURIComponent(details.dataset.spanId)}}`,{{cache:'no-store'}}),evidence=await evidenceResponse.json();if(!evidenceResponse.ok)throw new Error(evidence.detail||'Evidence could not be loaded');const page=Number(evidence.page_start),pdfUrl=`/library/${{encodeURIComponent(evidence.paper_id)}}/pdf/view?page=${{page}}`;content.innerHTML=`<p><strong>${{escapeHtml(evidence.title)}}</strong> · Page ${{page}}${{evidence.section?` · ${{escapeHtml(evidence.section)}}`:''}}</p><blockquote>${{escapeHtml(evidence.quote_text)}}</blockquote><p class="muted">This is the exact stored source used for the answer above.</p><p><a class="back-button" href="${{pdfUrl}}" target="_blank" rel="noopener">Open original PDF at page ${{page}}</a></p>`;details.dataset.loaded='true';}}
          catch(error){{content.innerHTML=`<p class="error">${{escapeHtml(error.message)}}</p>`;delete details.dataset.loaded;}}
        }}));
      }}catch(error){{panel.innerHTML=`<span class="badge warn">error</span><p>${{escapeHtml(error.message)}}</p>`;}}
      finally{{button.disabled=false;button.textContent='Retrieve and answer';}}
    }});
    function escapeHtml(value){{const element=document.createElement('div');element.textContent=String(value);return element.innerHTML;}}
    </script>
    """
    return shell("Ask", body)


def upload_view(
    runs: list[dict[str, object]], *, max_upload_bytes: int, max_pdf_pages: int
) -> str:
    activity = (
        "".join(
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
        )
        or "<p class='muted'>No ingestion runs yet.</p>"
    )
    limit_mb = max_upload_bytes / (1024 * 1024)
    body = f"""
    <h1>Upload papers</h1><p class="muted">PDFs are validated, hashed, durably queued, parsed, extracted, verified, and atomically activated.</p>
    <div class="cols"><section>
      <div class="card"><form id="upload-form" novalidate>
        <label>PDF<input required id="pdf-file" type="file" name="file" accept=".pdf,application/pdf"></label>
        <p id="file-summary" class="file-summary muted" aria-live="polite">No file selected.</p>
        <p class="muted">PDF only, up to {limit_mb:g} MB and {max_pdf_pages} pages. Password-protected or structurally invalid PDFs are rejected.</p>
        <label>Title (optional)<input name="title"></label><label>Authors as JSON array<input name="authors_json" value="[]"></label><label>DOI (optional)<input name="doi"></label>
        <button id="upload-button" type="submit">Validate and queue</button>
      </form></div>
      <section id="upload-status" class="card status-panel" role="status" aria-live="polite" hidden>
        <span id="status-badge" class="badge">waiting</span><h2 id="status-title">Upload status</h2><p id="status-message"></p>
        <div id="progress-track" class="progress-track" role="progressbar" aria-label="Upload progress" aria-valuemin="0" aria-valuemax="100" aria-valuenow="0"><div id="upload-progress" class="progress-bar"></div></div>
        <div id="status-details" class="muted"></div><div id="status-actions" class="status-actions"></div>
      </section>
    </section><section><h2>Activity</h2><div id="activity-list">{activity}</div></section></div>
    <script>
    const form=document.querySelector('#upload-form'),fileInput=document.querySelector('#pdf-file'),button=document.querySelector('#upload-button');
    const panel=document.querySelector('#upload-status'),badge=document.querySelector('#status-badge'),statusTitle=document.querySelector('#status-title'),message=document.querySelector('#status-message'),details=document.querySelector('#status-details'),actions=document.querySelector('#status-actions');
    const progressTrack=document.querySelector('#progress-track'),progress=document.querySelector('#upload-progress'),activityList=document.querySelector('#activity-list');
    const maxBytes={max_upload_bytes},allowedTypes=new Set(['','application/pdf','application/x-pdf','application/octet-stream']);
    const stages={{I0_validate:'Validate and register PDF',I1_parse:'Parse PDF with GROBID',I2_extract:'Extract claims and evidence',I3_verify:'Verify claims against source',I6_activate:'Activate verified paper'}};
    let currentRunId=null,pollBusy=false;
    function escapeHtml(value){{const element=document.createElement('div');element.textContent=String(value??'');return element.innerHTML;}}
    function humanBytes(bytes){{if(bytes<1024)return `${{bytes}} B`;if(bytes<1024*1024)return `${{(bytes/1024).toFixed(1)}} KB`;return `${{(bytes/1024/1024).toFixed(1)}} MB`;}}
    function humanDuration(seconds){{if(seconds==null)return 'unavailable';const total=Math.max(0,Math.round(seconds));if(total<60)return `${{total}} sec`;const minutes=Math.round(total/60);if(minutes<60)return `${{minutes}} min`;const hours=Math.floor(minutes/60),remainder=minutes%60;return remainder?`${{hours}} hr ${{remainder}} min`:`${{hours}} hr`;}}
    function timingHtml(timing){{if(!timing||timing.eta_lower_seconds==null)return '';const estimate=timing.eta_lower_seconds===timing.eta_upper_seconds?humanDuration(timing.eta_lower_seconds):`${{humanDuration(timing.eta_lower_seconds)}}–${{humanDuration(timing.eta_upper_seconds)}}`;const basis=timing.basis==='local_history'?`${{timing.historical_sample_count}} local stage samples`:'conservative laptop baseline';return `<strong>Estimated completion:</strong> ${{estimate}} remaining<br><span class="muted">Elapsed ${{humanDuration(timing.elapsed_seconds)}} · ${{escapeHtml(timing.confidence)}} confidence · ${{escapeHtml(basis)}}. This range updates as stages finish.</span><br>`;}}
    function setProgress(value,visible=true){{const bounded=Math.max(0,Math.min(100,Math.round(value)));progressTrack.hidden=!visible;progress.style.width=`${{bounded}}%`;progressTrack.setAttribute('aria-valuenow',String(bounded));}}
    function showStatus(kind,title,text,extra=''){{panel.hidden=false;panel.className=`card status-panel ${{kind==='success'?'success':kind==='failure'?'failure':''}}`;badge.className=`badge ${{kind==='success'?'ok':kind==='failure'?'error':'warn'}}`;badge.textContent=kind;statusTitle.textContent=title;message.textContent=text;details.innerHTML=extra;actions.innerHTML='';}}
    function selectedFileError(){{const file=fileInput.files[0];if(!file)return 'Choose a PDF file first.';if(!file.name.toLowerCase().endsWith('.pdf'))return 'This file does not have a .pdf extension.';if(!allowedTypes.has(file.type))return `The browser reports an unsupported file type: ${{file.type}}.`;if(file.size>maxBytes)return `This file is ${{humanBytes(file.size)}}; the limit is ${{humanBytes(maxBytes)}}.`;try{{const authors=JSON.parse(form.authors_json.value||'[]');if(!Array.isArray(authors)||!authors.every(v=>typeof v==='string'))return 'Authors must be a JSON array of strings, for example ["Ada Lovelace"].';}}catch(error){{return `Authors JSON is invalid: ${{error.message}}`;}}return null;}}
    fileInput.addEventListener('change',()=>{{const file=fileInput.files[0],summary=document.querySelector('#file-summary');if(!file){{summary.textContent='No file selected.';return;}}summary.textContent=`Selected: ${{file.name}} (${{humanBytes(file.size)}})`;const error=selectedFileError();if(error){{showStatus('failure','File cannot be uploaded',error);setProgress(0,false);}}else if(!panel.hidden&&currentRunId===null){{panel.hidden=true;}}}});
    form.addEventListener('submit',event=>{{event.preventDefault();submitUpload(false);}});
    function submitUpload(allowDuplicate){{
      const clientError=selectedFileError();if(clientError){{showStatus('failure','Check the upload fields',clientError);setProgress(0,false);return;}}
      button.disabled=true;currentRunId=null;showStatus('uploading','Uploading PDF','Transferring the selected file to the local server. Your fields will remain in place.');setProgress(0,true);
      const payload=new FormData(form);if(allowDuplicate)payload.set('allow_probable_duplicate','true');
      const xhr=new XMLHttpRequest();xhr.open('POST','/api/uploads');xhr.timeout=180000;
      xhr.upload.onprogress=event=>{{if(event.lengthComputable){{const percent=event.loaded/event.total*100;setProgress(percent);message.textContent=`Uploading ${{humanBytes(event.loaded)}} of ${{humanBytes(event.total)}} (${{Math.round(percent)}}%).`;}}}};
      xhr.upload.onload=()=>{{showStatus('validating','Validating PDF','Upload complete. Checking PDF structure, page count, hash, and duplicates.');setProgress(100,true);}};
      xhr.onload=()=>{{button.disabled=false;let data;try{{data=JSON.parse(xhr.responseText||'{{}}');}}catch(error){{showStatus('failure','Unexpected server response','The server did not return readable JSON. Check the API log.');setProgress(0,false);return;}}if(xhr.status>=200&&xhr.status<300)handleAccepted(data);else handleUploadFailure(data.detail||{{}},xhr.status);}};
      xhr.onerror=()=>{{button.disabled=false;showStatus('failure','Could not reach the server','The connection failed before the server responded. Confirm the local API is running, then try again.');setProgress(0,false);}};
      xhr.ontimeout=()=>{{button.disabled=false;showStatus('failure','Upload timed out','The server did not respond within three minutes. The form is preserved; check Activity before retrying.');setProgress(0,false);refreshActivity();}};
      xhr.send(payload);
    }}
    function handleAccepted(data){{currentRunId=data.run_id;showStatus('success','PDF accepted and queued',`${{data.original_filename}} passed validation: ${{data.page_count}} page(s), ${{humanBytes(data.byte_count)}}. Processing continues in the background.`,`Run <code>${{escapeHtml(data.run_id)}}</code><br>SHA-256 <code>${{escapeHtml(data.source_sha256)}}</code>`);setProgress(100,true);actions.innerHTML=`<a href="/api/runs/${{encodeURIComponent(data.run_id)}}">View run details</a>`;refreshActivity();pollCurrentRun();}}
    function handleUploadFailure(detail,status){{const code=detail.code||`http_${{status}}`;const guidance={{invalid_pdf:'Choose an unencrypted, structurally valid PDF and try again.',upload_too_large:`Choose a PDF no larger than ${{humanBytes(maxBytes)}}.`,pdf_page_limit_exceeded:'Choose a shorter PDF or raise the configured page limit.',invalid_authors:'Enter authors as a JSON array of strings.',exact_duplicate:'This exact PDF is already registered; no second copy was created.',probable_duplicate:'A matching title or DOI already exists. Review it before creating another record.'}};showStatus('failure',`Upload rejected: ${{code}}`,detail.message||'The server rejected this upload.',escapeHtml(guidance[code]||'Correct the problem and retry; your form has been preserved.'));setProgress(0,false);
      if(code==='exact_duplicate'&&detail.existing){{const existing=detail.existing;actions.innerHTML=`<a href="/library/${{encodeURIComponent(existing.paper_id)}}">Open existing paper</a>${{existing.run_id?`<a href="/api/runs/${{encodeURIComponent(existing.run_id)}}">View existing run</a>`:''}}`;}}
      if(code==='probable_duplicate'&&Array.isArray(detail.candidates)){{details.innerHTML+=detail.candidates.map(item=>`<p>Possible match: <a href="/library/${{encodeURIComponent(item.paper_id)}}">${{escapeHtml(item.title)}}</a> (${{escapeHtml(item.reason)}})</p>`).join('');if(detail.can_override){{const override=document.createElement('button');override.type='button';override.className='secondary';override.textContent='Upload as a separate paper anyway';override.addEventListener('click',()=>submitUpload(true));actions.appendChild(override);}}}}
    }}
    function statusLabel(run){{if(run.cancel_requested&&run.status==='running')return 'Cancellation requested';if(run.status==='active')return 'Complete and active';if(run.status==='cancelled')return 'Cancelled';if(run.status==='failed')return 'Failed';if(run.status==='running')return 'Running';if(run.status==='queued')return 'Queued';return run.status;}}
    function runCard(run){{const current=run.run_id===currentRunId?' current':'';const title=run.title?`<br>${{escapeHtml(run.title)}}`:'';const failure=run.error_message?`<p class="error"><code>${{escapeHtml(run.error_code||'unknown')}}</code><br>${{escapeHtml(run.error_message)}}</p><a href="/help?code=${{encodeURIComponent(run.error_code||'unknown')}}&run=${{encodeURIComponent(run.run_id)}}">What happened and how do I fix it?</a>`:'';return `<div class="card activity${{current}}"><b>${{escapeHtml(statusLabel(run))}}</b> &middot; ${{escapeHtml(stages[run.current_step]||run.current_step||'complete')}}${{title}}<br><span class="muted">${{escapeHtml(run.run_id)}}</span>${{failure}}</div>`;}}
    function addCancelAction(runId){{const cancel=document.createElement('button');cancel.type='button';cancel.className='secondary';cancel.textContent='Cancel ingestion';let armed=false;cancel.addEventListener('click',()=>{{if(!armed){{armed=true;cancel.className='danger-button';cancel.textContent='Confirm cancel';message.textContent='Confirm to stop after the current safe checkpoint. Completed active evidence will not be changed.';return;}}requestCancellation(runId,cancel);}});actions.appendChild(cancel);}}
    async function requestCancellation(runId,cancelButton){{cancelButton.disabled=true;cancelButton.textContent='Requesting cancellation…';try{{const response=await fetch(`/api/runs/${{encodeURIComponent(runId)}}/cancel`,{{method:'POST'}}),data=await response.json();if(!response.ok)throw new Error(data.detail||'Cancellation request failed');showStatus(data.status==='cancelled'?'success':'processing',data.status==='cancelled'?'Ingestion cancelled':'Cancellation requested',data.message,`Run <code>${{escapeHtml(runId)}}</code>`);setProgress(0,false);if(data.status==='cancelled'){{addResumeAction(runId);currentRunId=null;}}else{{currentRunId=runId;}}refreshActivity();}}catch(error){{showStatus('failure','Cancellation failed',error.message);setProgress(0,false);}}}}
    function addResumeAction(runId){{const resume=document.createElement('button');resume.type='button';resume.className='secondary';resume.textContent='Resume ingestion';resume.addEventListener('click',()=>resumeRun(runId,resume));actions.appendChild(resume);}}
    async function resumeRun(runId,resumeButton){{resumeButton.disabled=true;resumeButton.textContent='Resuming…';try{{const response=await fetch(`/api/runs/${{encodeURIComponent(runId)}}/resume`,{{method:'POST'}}),data=await response.json();if(!response.ok)throw new Error(data.detail||'Resume failed');currentRunId=runId;showStatus('processing','Ingestion requeued','Processing will resume from the last safe stage.',`Run <code>${{escapeHtml(runId)}}</code>`);refreshActivity();pollCurrentRun();}}catch(error){{showStatus('failure','Resume failed',error.message);setProgress(0,false);}}}}
    async function refreshActivity(){{if(pollBusy)return;pollBusy=true;try{{const response=await fetch('/api/runs?limit=20',{{cache:'no-store'}});if(response.ok){{const runs=await response.json();activityList.innerHTML=runs.length?runs.map(runCard).join(''):'<p class="muted">No ingestion runs yet.</p>';if(!currentRunId){{const ongoing=runs.find(run=>['queued','running','retrying','staged'].includes(run.status));if(ongoing)currentRunId=ongoing.run_id;}}}}}}finally{{pollBusy=false;}}}}
    async function pollCurrentRun(){{if(!currentRunId)return;try{{const response=await fetch(`/api/runs/${{encodeURIComponent(currentRunId)}}`,{{cache:'no-store'}});if(!response.ok)return;const data=await response.json(),run=data.run,stage=stages[run.current_step]||run.current_step||'complete';if(run.status==='failed'){{const diagnosis=data.diagnostics||{{}},items=(diagnosis.failed_items||[]).slice(0,3).map(item=>`<div class="help-item"><strong>${{escapeHtml(item.statement)}}</strong><br><span class="error">${{escapeHtml(item.reason)}}</span></div>`).join('');showStatus('failure',diagnosis.title||`Processing failed at: ${{stage}}`,diagnosis.summary||run.error_message||'The run failed without a detailed message.',`Run <code>${{escapeHtml(run.run_id)}}</code><br>Error code: <code>${{escapeHtml(run.error_code||'unknown')}}</code>${{items}}`);setProgress(0,false);actions.innerHTML=`<a href="${{escapeHtml(diagnosis.help_url||'/help')}}">Troubleshoot this failure</a><a href="/api/runs/${{encodeURIComponent(run.run_id)}}">Inspect run details</a>`;currentRunId=null;}}else if(run.status==='cancelled'){{showStatus('success','Ingestion cancelled','The registered PDF and completed checkpoints were preserved. No cancelled result was activated.',`Run <code>${{escapeHtml(run.run_id)}}</code>`);setProgress(0,false);addResumeAction(run.run_id);currentRunId=null;}}else if(run.cancel_requested){{showStatus('processing','Cancellation requested','The current external call may finish. Completed safe checkpoints are preserved, and nothing will be activated.',`Run <code>${{escapeHtml(run.run_id)}}</code><br>Current stage: ${{escapeHtml(stage)}}`);setProgress(0,false);}}else if(run.status==='active'){{showStatus('success','Paper is ready','Parsing, extraction, verification, and activation completed successfully.',`Run <code>${{escapeHtml(run.run_id)}}</code>`);setProgress(100,true);actions.innerHTML=`<a href="/library/${{encodeURIComponent(run.paper_id)}}">Open paper</a><a href="/ask">Ask this paper</a>`;currentRunId=null;}}else{{showStatus('processing',`${{statusLabel(run)}}: ${{stage}}`,'The upload is safely registered. Background processing is still underway.',`${{timingHtml(data.timing)}}Run <code>${{escapeHtml(run.run_id)}}</code>`);setProgress(100,true);actions.innerHTML=`<a href="/api/runs/${{encodeURIComponent(run.run_id)}}">View run details</a>`;addCancelAction(run.run_id);}}}}catch(error){{details.innerHTML=`Run registered, but live status could not be refreshed: ${{escapeHtml(error.message)}}`;}}finally{{refreshActivity();}}}}
    refreshActivity();
    setInterval(()=>{{if(!document.hidden){{refreshActivity();pollCurrentRun();}}}},2000);
    </script>
    """
    return shell("Upload", body)


def help_view(
    guides: dict[str, dict[str, object]],
    *,
    diagnostic: dict[str, object] | None = None,
    run: dict[str, object] | None = None,
) -> str:
    selected = ""
    if diagnostic is not None:
        steps = "".join(
            f"<li>{escape(str(step))}</li>" for step in diagnostic.get("steps", [])
        )
        failed_items = "".join(
            "<div class='help-item'>"
            f"<p>{escape(str(item['statement']))}</p>"
            f"<p class='error'>{escape(str(item['reason']))}</p>"
            + (
                f"<a href='/help/runs/{escape(str(run['run_id']))}/evidence/"
                f"{escape(str(item['span_id']))}'>Inspect cited evidence</a>"
                if item.get("span_id") and run is not None
                else "<span class='muted'>No evidence span was retained.</span>"
            )
            + "</div>"
            for item in diagnostic.get("failed_items", [])
        )
        run_line = ""
        if run is not None:
            run_line = (
                f"<p class='muted'>Run <code>{escape(str(run['run_id']))}</code> · "
                f"stage {escape(str(run.get('current_step') or 'complete'))} · "
                f"status {escape(str(run['status']))}</p>"
                f"<p><a href='/api/runs/{escape(str(run['run_id']))}'>Open complete run details</a></p>"
            )
        selected = f"""
        <section class="card status-panel failure">
          <span class="badge error">{escape(str(diagnostic["error_code"]))}</span>
          <h2>{escape(str(diagnostic["title"]))}</h2>
          <p>{escape(str(diagnostic["summary"]))}</p>{run_line}
          <h3>What to do next</h3><ol>{steps}</ol>
          {f"<h3>Failed verification items</h3>{failed_items}" if failed_items else ""}
        </section>
        """
    cards = "".join(
        f"<article class='card'><span class='badge'>{escape(code)}</span>"
        f"<h2>{escape(str(guide['title']))}</h2>"
        f"<p>{escape(str(guide['summary']))}</p>"
        f"<a href='/help?code={escape(code)}'>Troubleshoot this error</a></article>"
        for code, guide in guides.items()
    )
    return shell(
        "Help",
        "<h1>Troubleshooting</h1>"
        "<p class='muted'>Error codes are stable identifiers. The explanation, affected stage, "
        "and safe recovery choices below are the useful part.</p>"
        f"{selected}<h2>Error guide</h2><div class='grid'>{cards}</div>",
    )


def diagnostic_evidence_view(item: dict[str, object]) -> str:
    body = f"""
    <p><a href="/help?run={escape(str(item["run_id"]))}">← Back to run troubleshooting</a></p>
    <h1>Diagnostic evidence</h1>
    <section class="card status-panel failure">
      <span class="badge error">Not verified · not active evidence</span>
      <h2>Extracted claim</h2><p>{escape(str(item["claim_text"]))}</p>
      <h2>Model-cited quote</h2><blockquote>{escape(str(item["quote_text"]))}</blockquote>
      <h2>Parsed source context</h2><blockquote>{escape(str(item.get("source_text") or "Source context unavailable"))}</blockquote>
      <p>Page {escape(str(item["page_start"]))} · {escape(str(item.get("section") or "unsectioned"))}</p>
      <h2>Verifier reason</h2><p class="error">{escape(str(item.get("reason") or "No verifier reason was retained."))}</p>
      <p class="muted">This inspector is intentionally separate from the active evidence ledger. It exists only to diagnose a failed run and cannot be cited by answers.</p>
    </section>
    """
    return shell("Diagnostic evidence", body)


def review_view(pending_items: list[dict[str, object]]) -> str:
    cards = ""
    for item in pending_items:
        evidence = "".join(
            f"<blockquote>{escape(str(span['quote_text']))}</blockquote>"
            f"<p>Page {escape(str(span['page_start']))} · "
            f"{escape(str(span.get('section') or 'unsectioned'))} · "
            f"{escape(str(span['source_kind']))} · "
            f"<a href='/library/{escape(str(item['paper_id']))}/pdf/view?page={int(span['page_start'])}'>Open PDF at this page</a></p>"
            for span in item["evidence"]
        )
        verification = item.get("verification") or {}
        decision_reasons = review_reason_fields(
            "Why are you accepting or rejecting this claim?",
            (
                "The evidence supports the complete claim",
                "I corrected the wording to match the evidence",
                "The evidence does not support the claim",
                "This is a duplicate or garbage extraction",
            ),
        )
        cards += f"""
        <article class="card review-item" data-claim-id="{escape(str(item["claim_id"]))}">
          <span class="badge warn">excluded · needs review</span>
          <h2>{escape(str(item["claim_kind"]).replace("_", " ").title())}</h2>
          <p class="muted">{escape(str(item["title"]))}</p>
          <h3>Extracted claim</h3><p>{escape(str(item["claim_text"]))}</p>
          <h3>Exact source evidence</h3>{evidence}
          <h3>Why verification stopped it</h3>
          <p class="error">{escape(str(item.get("verifier_reason") or "No verifier reason was retained."))}</p>
          <details class="help-item"><summary>Technical verification statuses</summary>
            <p class="muted">Claim wording: {escape(str(verification.get("faithfulness") or "not checked"))} · Source context: {escape(str(verification.get("context") or "not checked"))} · Hedges: {escape(str(verification.get("hedge") or "not checked"))}</p>
          </details>
          <form class="review-form claim-decision-form">
            <label>Claim category
              <select name="proposed_claim_kind">
                {"".join(f'<option value="{kind}" {"selected" if kind == item["claim_kind"] else ""}>{kind.replace("_", " ").title()}</option>' for kind in ("problem", "method", "dataset", "limitation", "key_result"))}
              </select>
            </label>
            <label>Claim to add to the answerable ledger
              <textarea required minlength="10" maxlength="4000" name="proposed_claim_text">{escape(str(item["claim_text"]))}</textarea>
            </label>
            {decision_reasons}
            <label><input type="checkbox" name="confirm" value="true" style="width:auto"> I checked the original PDF and the exact quote supports the complete wording above.</label>
            <div class="status-actions">
              <button class="approve-button" type="submit" data-action="accept">Accept reviewed claim</button>
              <button class="danger-button reject-button" type="submit" data-action="reject">Reject and archive</button>
            </div>
            <p class="muted">Accept requires source confirmation. Reject keeps an audit record and can be revoked later.</p>
          </form>
          <div class="review-result" role="status" aria-live="polite"></div>
        </article>
        """
    if not cards:
        cards = (
            "<section class='card'><span class='badge ok'>clear</span>"
            "<h2>No excluded claims need review</h2>"
            "<p class='muted'>Claims appear here only when automatic verification blocks them.</p></section>"
        )
    body = f"""
    <h1>Review claims</h1>
    <p class="muted">Only unresolved problems stay in this queue. Accepting a claim creates an evidence-linked revision; rejecting it archives the bad extraction. Neither action erases the original.</p>
    <p><a class="back-button" href="/archive">Open Archive and decision log</a></p>
    <h2>Needs your decision ({len(pending_items)})</h2>
    {cards}
    <script>
    function escapeHtml(value){{const element=document.createElement('div');element.textContent=String(value);return element.innerHTML;}}
    async function submitReview(form,url,workingLabel,button){{const container=form.closest('.review-item,.archive-item'),result=container.querySelector('.review-result'),buttons=form.querySelectorAll('button');buttons.forEach(item=>item.disabled=true);const originalLabel=button.textContent;button.textContent=workingLabel;try{{const response=await fetch(url,{{method:'POST',body:new FormData(form)}}),data=await response.json();if(!response.ok)throw new Error(data.detail?.message||data.detail||'Review action failed');window.location.reload();}}catch(error){{result.innerHTML=`<p class="error">${{escapeHtml(error.message)}}</p>`;buttons.forEach(item=>item.disabled=false);button.textContent=originalLabel;}}}}
    {REASON_CONTROLS_SCRIPT}
    document.querySelectorAll('.claim-decision-form').forEach(form=>form.addEventListener('submit',event=>{{event.preventDefault();const card=form.closest('.review-item'),action=event.submitter?.dataset.action;if(!prepareReason(form))return;if(action==='accept'&&!form.confirm.checked){{card.querySelector('.review-result').innerHTML='<p class="error">Confirm that you checked the original PDF before accepting.</p>';return;}}const rejecting=action==='reject',url=rejecting?`/api/reviews/claims/${{encodeURIComponent(card.dataset.claimId)}}/reject`:`/api/reviews/claims/${{encodeURIComponent(card.dataset.claimId)}}`;submitReview(form,url,rejecting?'Archiving…':'Recording review…',event.submitter);}}));
    </script>
    """
    return shell("Review", body)


def review_archive_view(archive_items: list[dict[str, object]]) -> str:
    archive_cards = ""
    status_labels = {
        "approved": "accepted",
        "edited": "accepted with edits",
        "rejected": "rejected as bad extraction",
        "reversed": "decision revoked",
    }
    for item in archive_items:
        events = "".join(
            f"<li><strong>{escape(str(event['action']).replace('_', ' '))}</strong> · "
            f"{escape(str(event.get('reason') or 'No reason recorded'))} "
            f"<span class='muted'>({escape(str(event['created_at']))})</span></li>"
            for event in item.get("events", [])
        )
        replacement = (
            f"<h4>Reviewed replacement</h4><p>{escape(str(item['revised_claim_text']))}</p>"
            if item.get("revised_claim_text")
            else ""
        )
        source_link = (
            f"<p><a href='/library/{escape(str(item['paper_id']))}/pdf/view?page={int(item['evidence_page'])}'>Open source PDF at page {int(item['evidence_page'])}</a></p>"
            if item.get("evidence_page")
            else ""
        )
        revoke = ""
        if item["status"] != "reversed":
            reopen_reasons = review_reason_fields(
                "Why are you reopening this item?",
                (
                    "I want to re-check the source",
                    "The prior decision was mistaken",
                    "New context changed my decision",
                ),
            )
            revoke = f"""
            <form class="revoke-review-form" data-correction-id="{escape(str(item["correction_id"]))}">
              {reopen_reasons}
              <button class="secondary revoke-button" type="submit">Revoke decision and return to queue</button>
            </form>
            """
        archive_cards += f"""
        <article class="card archive-item">
          <span class="badge {"warn" if item["status"] == "reversed" else "ok"}">{escape(status_labels.get(str(item["status"]), str(item["status"])))}</span>
          <h3>{escape(str(item["source_claim_kind"]).replace("_", " ").title())} · {escape(str(item["title"]))}</h3>
          <h4>Original extracted claim</h4><p>{escape(str(item["source_claim_text"]))}</p>
          {source_link}
          {replacement}
          <details class="help-item"><summary>Decision history</summary><ul>{events or "<li>No events recorded.</li>"}</ul></details>
          {revoke}
          <div class="review-result" role="status" aria-live="polite"></div>
        </article>
        """
    if not archive_cards:
        archive_cards = "<section class='card'><p class='muted'>No review decisions have been archived yet.</p></section>"
    body = f"""
    <h1>Archive and decision log ({len(archive_items)})</h1>
    <p class="muted">Every accepted, edited, rejected, or revoked decision remains here. Active decisions can be revoked and returned to the review queue.</p>
    <p><a class="back-button" href="/review">← Back to review queue</a></p>
    {archive_cards}
    <script>
    function escapeHtml(value){{const element=document.createElement('div');element.textContent=String(value);return element.innerHTML;}}
    async function submitReview(form,url,workingLabel,button){{const container=form.closest('.archive-item'),result=container.querySelector('.review-result'),buttons=form.querySelectorAll('button');buttons.forEach(item=>item.disabled=true);const originalLabel=button.textContent;button.textContent=workingLabel;try{{const response=await fetch(url,{{method:'POST',body:new FormData(form)}}),data=await response.json();if(!response.ok)throw new Error(data.detail?.message||data.detail||'Review action failed');window.location.reload();}}catch(error){{result.innerHTML=`<p class="error">${{escapeHtml(error.message)}}</p>`;buttons.forEach(item=>item.disabled=false);button.textContent=originalLabel;}}}}
    {REASON_CONTROLS_SCRIPT}
    document.querySelectorAll('.revoke-review-form').forEach(form=>form.addEventListener('submit',event=>{{event.preventDefault();if(!prepareReason(form))return;submitReview(form,`/api/reviews/${{encodeURIComponent(form.dataset.correctionId)}}/revoke`,'Reopening…',form.querySelector('.revoke-button'));}}));
    </script>
    """
    return shell("Archive", body)


def library_view(papers: list[dict[str, object]]) -> str:
    cards = (
        "".join(
            f"<article class='card'><span class='badge {('ok' if p['status'] == 'active' else 'warn')}'>{escape(str(p['status']))}</span><h2><a class='paper-link' href='/library/{escape(str(p['paper_id']))}'>{escape(str(p['title']))}</a></h2><p class='muted'>{escape(str(p.get('doi') or 'No DOI'))}</p><small>{escape(str(p['paper_id']))}</small></article>"
            for p in papers
        )
        or "<p class='muted'>No papers registered.</p>"
    )
    body = f"""
    <h1>Library</h1><div class='grid'>{cards}</div>
    <script>
    const libraryScrollKey='library-scroll-position';
    if('scrollRestoration' in history)history.scrollRestoration='manual';
    function restoreLibraryScroll(){{const saved=sessionStorage.getItem(libraryScrollKey);if(saved!==null)requestAnimationFrame(()=>window.scrollTo(0,Number(saved)));}}
    document.querySelectorAll('.paper-link').forEach(link=>link.addEventListener('click',()=>sessionStorage.setItem(libraryScrollKey,String(window.scrollY))));
    window.addEventListener('pageshow',restoreLibraryScroll);restoreLibraryScroll();
    </script>
    """
    return shell("Library", body)


def pdf_page_view(*, paper_id: str, title: str, page: int, page_count: int) -> str:
    safe_paper_id = escape(paper_id)
    previous = (
        f'<a href="/library/{safe_paper_id}/pdf/view?page={page - 1}">← Previous page</a>'
        if page > 1
        else ""
    )
    following = (
        f'<a href="/library/{safe_paper_id}/pdf/view?page={page + 1}">Next page →</a>'
        if page < page_count
        else ""
    )
    body = f"""
    <p><a href="/library/{safe_paper_id}">← {escape(title)}</a></p>
    <h1>{escape(title)}</h1>
    <section class="card">
      <div class="status-actions">{previous}<strong>Page {page} of {page_count}</strong>{following}</div>
      <p><a href="/library/{safe_paper_id}/pdf?download=true">Download the original PDF</a></p>
      <img class="pdf-page" src="/library/{safe_paper_id}/pdf/pages/{page}.png" alt="{escape(title)}, page {page}">
    </section>
    """
    return shell(f"{title} · page {page}", body)


def paper_view(result: dict[str, object]) -> str:
    paper = result["paper"]
    paper_id = escape(str(paper["paper_id"]))
    extraction = result["extraction"] or {}
    grouped: dict[str, list[dict[str, object]]] = {}
    for claim in result["claims"]:
        grouped.setdefault(str(claim["claim_kind"]), []).append(claim)
    sections = ""
    for kind, claims in grouped.items():
        items = ""
        for claim in claims:
            evidence = "".join(
                f"<p><a class='evidence-link' href='/evidence/{escape(str(span['span_id']))}'>Evidence · p.{span['page_start']}</a> — {escape(str(span['quote_text']))}</p>"
                for span in claim["evidence"]
            )
            items += f"<div class='claim'><span class='badge ok'>{escape(str(claim['verification_status']))}</span><p>{escape(str(claim['claim_text']))}</p><p class='muted'>Hedges: {escape(str(claim['hedges'] or 'none recorded'))}</p>{evidence}</div>"
        sections += f"<section class='card'><h2>{escape(kind.replace('_', ' ').title())}</h2>{items}</section>"
    summary = escape(
        str(extraction.get("navigation_summary") or "No navigation summary")
    )
    body = f"""
    <p><a class="back-button" href="/library">← Back to library</a></p>
    <h1>{escape(str(paper["title"]))}</h1><p class='muted'>{escape(", ".join(paper["authors"]))}</p>
    <div class='card'><span class='badge warn'>Not evidence</span><h2>Navigation summary</h2><p>{summary}</p></div>{sections}
    <script>
    const paperScrollKey='paper-scroll-position:{paper_id}';
    if('scrollRestoration' in history)history.scrollRestoration='manual';
    function restorePaperScroll(){{const saved=sessionStorage.getItem(paperScrollKey);if(saved!==null)requestAnimationFrame(()=>window.scrollTo(0,Number(saved)));}}
    document.querySelectorAll('.evidence-link').forEach(link=>link.addEventListener('click',()=>sessionStorage.setItem(paperScrollKey,String(window.scrollY))));
    window.addEventListener('pageshow',restorePaperScroll);restorePaperScroll();
    </script>
    """
    return shell(str(paper["title"]), body)


def evidence_view(item: dict[str, object]) -> str:
    boxes = escape(str(item["bbox"]))
    pdf_url = f"/library/{escape(str(item['paper_id']))}/pdf/view?page={int(item['page_start'])}"
    body = f"""
    <p><a class="back-button" href="/library/{escape(str(item["paper_id"]))}">← Back to paper</a></p><h1>Evidence inspector</h1>
    <div class="card"><span class="badge ok">{escape(str(item["verification_status"]))}</span><h2>Curated claim</h2><p>{escape(str(item["claim_text"]))}</p><h2>Verbatim evidence</h2><blockquote>{escape(str(item["quote_text"]))}</blockquote><p>{escape(str(item["title"]))} · Page {item["page_start"]} · {escape(str(item.get("section") or "unsectioned"))}</p><p><a href="{pdf_url}">Open the original PDF at this page</a></p><details class="help-item"><summary>Technical source anchor</summary><p class="muted">Source coordinates: {boxes}</p><p class="muted">Coordinates are retained for exact anchoring, verification, reprocessing checks, and future page highlighting. Normal citations use the paper title and page.</p></details></div>
    <div class="card"><h2>Provenance</h2><p>Claim: <code>{escape(str(item["claim_id"]))}</code><br>Span: <code>{escape(str(item["span_id"]))}</code><br>Extraction: <code>{escape(str(item["extraction_id"]))}</code><br>Parse: <code>{escape(str(item["parse_id"]))}</code><br>Config: <code>{escape(str(item["model_config_version"]))}</code></p></div>
    """
    return shell("Evidence", body)
