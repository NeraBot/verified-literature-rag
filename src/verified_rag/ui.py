from __future__ import annotations

import json
from html import escape

STYLE = """
:root{color-scheme:light dark;font-family:Inter,system-ui,sans-serif;--bg:#0d1117;--panel:#161b22;--panel-raised:#1c2330;--line:#30363d;--text:#e6edf3;--muted:#8b949e;--accent:#58a6ff;--accent-soft:#1f3a5f;--ok:#3fb950;--warn:#d29922;--danger:#f85149}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text)}a{color:var(--accent)}nav{position:sticky;top:0;z-index:10;padding:1rem 2rem;background:#010409;border-bottom:1px solid var(--line);display:flex;gap:1.25rem;align-items:center}nav strong{margin-right:auto}main{max-width:1050px;margin:0 auto;padding:2rem}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:1rem}.card{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:1rem;margin-bottom:1rem}.muted{color:var(--muted)}.badge{display:inline-block;border:1px solid var(--line);border-radius:99px;padding:.2rem .55rem;font-size:.8rem}.ok{color:var(--ok)}.warn{color:var(--warn)}.error{color:var(--danger)}input,select,textarea,button{font:inherit;padding:.65rem;border-radius:8px;border:1px solid var(--line)}input,select,textarea{background:var(--bg);color:var(--text);width:100%;margin:.25rem 0 1rem}textarea{min-height:7rem;resize:vertical}button{background:#238636;color:white;cursor:pointer}button.secondary{background:#21262d}button.danger-button{background:#8e1519}button:disabled{opacity:.6;cursor:wait}blockquote{border-left:3px solid var(--accent);padding-left:1rem;margin-left:0}.claim{border-top:1px solid var(--line);padding-top:1rem;margin-top:1rem}.activity{font-family:ui-monospace,monospace;font-size:.9rem}.cols{display:grid;grid-template-columns:2fr 1fr;gap:1rem}.file-summary{margin:-.5rem 0 1rem}.status-panel{border-left:4px solid var(--accent)}.status-panel.success{border-left-color:var(--ok)}.status-panel.failure{border-left-color:var(--danger)}.progress-track{height:.65rem;background:#21262d;border-radius:99px;overflow:hidden;margin:.75rem 0}.progress-bar{height:100%;width:0;background:var(--accent);transition:width .2s}.progress-bar.indeterminate{width:38%;animation:progress-sweep 1.4s ease-in-out infinite}.progress-bar.complete{width:100%;background:var(--ok)}@keyframes progress-sweep{from{transform:translateX(-110%)}to{transform:translateX(290%)}}.status-actions{display:flex;gap:.75rem;flex-wrap:wrap;align-items:center;margin-top:1rem}.activity.current{border-color:var(--accent)}.help-item{border-top:1px solid var(--line);padding-top:.75rem;margin-top:.75rem}.pdf-page{display:block;width:100%;height:auto;background:white;border:1px solid var(--line);border-radius:8px}.back-button{display:inline-block;padding:.55rem .8rem;border:1px solid var(--line);border-radius:8px;background:#21262d;text-decoration:none}.reason-options{display:grid;gap:.55rem;margin:.5rem 0 1rem}.reason-option{display:flex;gap:.6rem;align-items:flex-start}.reason-option input{width:auto;margin:.2rem 0 0}.reason-option span{line-height:1.35}.other-reason-details[hidden]{display:none}.inline-evidence{margin:.75rem 0;border:1px solid var(--line);border-radius:8px;background:var(--bg)}.inline-evidence summary{cursor:pointer;padding:.75rem;color:var(--accent);font-weight:600}.inline-evidence[open] summary{border-bottom:1px solid var(--line)}.inline-evidence-content{padding:.75rem}.inline-evidence-content blockquote{margin-top:.5rem}.page-intro{max-width:760px;margin-bottom:1.5rem}.eyebrow{text-transform:uppercase;letter-spacing:.12em;font-size:.76rem;font-weight:700;color:var(--accent)}.privacy-banner{display:flex;gap:1rem;align-items:flex-start;background:linear-gradient(135deg,#132a22,var(--panel));border-color:#285d43}.privacy-mark{display:grid;place-items:center;flex:0 0 2.5rem;height:2.5rem;border-radius:50%;background:#173d2b;color:var(--ok);font-weight:800}.summary-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:.75rem;margin:1rem 0}.summary-item{background:var(--bg);border:1px solid var(--line);border-radius:10px;padding:.85rem}.summary-item strong{display:block;font-size:1.12rem;margin-top:.25rem}.setup-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(230px,1fr));gap:.85rem}.setup-choice{background:var(--panel-raised);border:1px solid var(--line);border-radius:10px;padding:1rem;display:flex;flex-direction:column}.setup-choice p{flex:1}.model-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:1rem}.model-card{position:relative;background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:1.1rem;display:flex;flex-direction:column;min-height:390px}.model-card.recommended{border-color:var(--accent);box-shadow:0 0 0 1px var(--accent-soft)}.model-card.selected{border-color:var(--ok)}.model-title{display:flex;justify-content:space-between;gap:.75rem;align-items:flex-start}.model-title h3{margin:.35rem 0}.model-copy{min-height:3.6rem}.model-specs{display:grid;grid-template-columns:1fr 1fr;gap:.55rem;margin:1rem 0}.model-spec{background:var(--bg);border-radius:8px;padding:.65rem}.model-spec small{display:block;color:var(--muted)}.model-actions{display:flex;gap:.55rem;flex-wrap:wrap;margin-top:auto}.model-actions button{flex:1}.button-link{display:inline-block;background:#238636;color:white;text-decoration:none;padding:.65rem;border-radius:8px;border:1px solid var(--line)}.button-link.secondary{background:#21262d}.operation-panel{position:sticky;bottom:1rem;z-index:8;box-shadow:0 10px 30px #0008}.readiness-list{display:grid;gap:.55rem;margin-top:1rem}.readiness-item{display:flex;gap:.65rem;align-items:flex-start;padding:.65rem;border-radius:8px;background:var(--bg)}.readiness-icon{font-weight:800}.compact{margin:.35rem 0}.digest{font-family:ui-monospace,monospace;font-size:.78rem;word-break:break-all}.section-heading{display:flex;justify-content:space-between;gap:1rem;align-items:end;margin:2rem 0 1rem}.evidence-card{border:1px solid var(--line);border-radius:10px;padding:1rem;margin-top:.8rem;background:var(--bg)}.evidence-card[hidden]{display:none}.evidence-card h3{margin:.65rem 0 .35rem}.evidence-card details{margin-top:.75rem}.evidence-filters{display:flex;gap:.5rem;flex-wrap:wrap;margin:1rem 0}.evidence-filter[aria-pressed=true]{box-shadow:0 0 0 2px var(--accent);background:var(--accent-soft)}.evidence-meta{display:flex;gap:.45rem;flex-wrap:wrap;align-items:center}.pdf-stage{position:relative;width:100%}.evidence-highlight{position:absolute;border:3px solid #ffbf00;background:rgba(255,191,0,.24);border-radius:3px;pointer-events:none;z-index:2}.evidence-highlight:focus{outline:3px solid white;outline-offset:2px}.highlight-label{display:inline-block;margin:.5rem 0;color:#ffcf40;font-weight:700}@media(prefers-reduced-motion:reduce){.progress-bar.indeterminate{animation:none;width:100%;opacity:.6}}@media(max-width:760px){.cols{grid-template-columns:1fr}nav{padding:1rem;gap:.75rem;overflow-x:auto}main{padding:1rem}.model-specs{grid-template-columns:1fr}.section-heading{align-items:start;flex-direction:column}}
"""


def shell(title: str, body: str) -> str:
    return f"""<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{escape(title)} · Verified Literature RAG</title><style>{STYLE}</style></head><body><nav><strong>Verified Literature RAG</strong><a href="/ask">Ask</a><a href="/upload">Upload</a><a href="/library">Library</a><a href="/review">Review</a><a href="/archive">Archive</a><a href="/setup">Setup</a><a href="/models">Local Models</a><a href="/help">Help</a><a href="/api/health">Health</a></nav><main>{body}</main></body></html>"""


def setup_view() -> str:
    body = r"""
    <header class="page-intro">
      <p class="eyebrow">First-run setup</p>
      <h1>Prepare local dependencies</h1>
      <p class="muted">The application, papers, prompts, indexes, and models remain on this device. Docker Desktop and Ollama require your consent during their official installation flows.</p>
    </header>

    <section class="card privacy-banner">
      <div class="privacy-mark">L</div>
      <div>
        <strong>Local services only</strong>
        <p class="compact muted">Docker Desktop runs the pinned local GROBID parser. Ollama provides local generation. Both services bind to this device only.</p>
      </div>
    </section>

    <section class="card">
      <div class="section-heading" style="margin-top:0">
        <div><p class="eyebrow">This device</p><h2 style="margin:.25rem 0">Readiness</h2></div>
        <button id="refresh-dependencies" class="secondary" type="button">Recheck</button>
      </div>
      <div id="system-summary" class="summary-grid" aria-live="polite"></div>
      <div id="dependency-list" class="readiness-list" aria-live="polite">
        <div class="readiness-item"><span class="readiness-icon">·</span><span>Checking local services…</span></div>
      </div>
      <h3>Active library review boundary</h3>
      <div id="setup-review-summary" class="summary-grid" aria-live="polite">
        <div class="summary-item"><span class="muted">Status</span><strong>Checking…</strong></div>
      </div>
      <p><a href="/review">Open the evidence Review workbench</a></p>
    </section>

    <section class="card">
      <p class="eyebrow">Accuracy boundary</p>
      <h2>Docker-backed parser, digest pinned</h2>
      <p class="muted">Docker Desktop is required for this Windows alpha. After you install it and accept Docker's terms, the app downloads and reuses the exact GROBID 0.9.0 full image validated by the parser benchmark. The container exposes only 127.0.0.1:8070, mounts no paper directory, and is never replaced with a lower-fidelity parser.</p>
    </section>

    <section id="setup-operation" class="card status-panel" role="status" aria-live="polite" hidden>
      <h2 id="setup-operation-title">Updating setup</h2>
      <p id="setup-operation-message" class="muted"></p>
      <div id="grobid-start-progress" hidden>
        <div id="grobid-progress-track" class="progress-track" role="progressbar" aria-label="GROBID startup progress" aria-valuemin="1" aria-valuemax="3">
          <div id="grobid-progress-bar" class="progress-bar"></div>
        </div>
        <p class="compact"><strong id="grobid-progress-stage"></strong></p>
        <p id="grobid-progress-detail" class="compact muted"></p>
      </div>
    </section>

    <script>
    const dependencyList=document.querySelector('#dependency-list');
    const systemSummary=document.querySelector('#system-summary');
    const setupReviewSummary=document.querySelector('#setup-review-summary');
    const operation=document.querySelector('#setup-operation');
    const operationTitle=document.querySelector('#setup-operation-title');
    const operationMessage=document.querySelector('#setup-operation-message');
    const grobidProgress=document.querySelector('#grobid-start-progress');
    const grobidProgressTrack=document.querySelector('#grobid-progress-track');
    const grobidProgressBar=document.querySelector('#grobid-progress-bar');
    const grobidProgressStage=document.querySelector('#grobid-progress-stage');
    const grobidProgressDetail=document.querySelector('#grobid-progress-detail');
    const refresh=document.querySelector('#refresh-dependencies');
    let setupRequestActive=false;
    let serverStartupActive=false;
    let startupPoll=null;
    function escapeHtml(value){const element=document.createElement('div');element.textContent=String(value??'');return element.innerHTML;}
    function humanBytes(value){const bytes=Number(value||0);if(bytes>=1024**3)return `${(bytes/1024**3).toFixed(1)} GiB`;if(bytes>=1024**2)return `${(bytes/1024**2).toFixed(0)} MiB`;return `${bytes} B`;}
    function showOperation(title,message,failure=false,keepProgress=false){operation.hidden=false;operation.className=`card status-panel ${failure?'failure':'success'}`;operationTitle.textContent=title;operationMessage.textContent=message;if(!keepProgress)grobidProgress.hidden=true;}
    function renderGrobidProgress(current){const elapsed=Math.round(current.elapsed_seconds||0),index=Number(current.phase_index||1),total=Number(current.phase_total||3);showOperation('Preparing the local GROBID parser',`A single startup is already running. Elapsed: ${elapsed}s. You can leave this page; setup will continue in the background.`,false,true);grobidProgress.hidden=false;grobidProgressStage.textContent=`Stage ${index} of ${total}: ${current.phase_label}`;grobidProgressDetail.textContent=current.phase_detail||'';grobidProgressTrack.setAttribute('aria-valuetext',`${current.phase_label}. ${current.phase_detail||''}`);if(current.state==='ready'){grobidProgressTrack.setAttribute('aria-valuenow',String(total));grobidProgressBar.className='progress-bar complete';}else{grobidProgressTrack.removeAttribute('aria-valuenow');grobidProgressBar.className='progress-bar indeterminate';}}
    async function requestJson(url,options={}){const response=await fetch(url,{cache:'no-store',...options});const data=await response.json();if(!response.ok)throw new Error(typeof data.detail==='string'?data.detail:data.detail?.message||'Setup operation failed.');return data;}
    function setSetupDisabled(disabled){refresh.disabled=disabled;dependencyList.querySelectorAll('[data-start]').forEach(button=>button.disabled=disabled);}
    function render(data){
      systemSummary.innerHTML=`<div class="summary-item"><span class="muted">System memory</span><strong>${escapeHtml(humanBytes(data.system.total_system_memory_bytes))}</strong></div><div class="summary-item"><span class="muted">Free storage</span><strong>${escapeHtml(humanBytes(data.system.available_disk_bytes))}</strong></div><div class="summary-item"><span class="muted">Boundary</span><strong>${data.local_only?'Local only':'Check configuration'}</strong></div>`;
      const review=data.active_corpus_review_summary||{};
      setupReviewSummary.innerHTML=`<div class="summary-item"><span class="muted">Pending parser tasks</span><strong>${Number(review.pending||0)}</strong></div><div class="summary-item"><span class="muted">Evidence needing review</span><strong>${Number(review.needs_review_evidence_objects||0)}</strong></div><div class="summary-item"><span class="muted">Linked pending tasks</span><strong>${Number(review.linked_pending_tasks||0)}</strong></div><div class="summary-item"><span class="muted">Unmaterialized risks</span><strong>${Number(review.unmaterialized_pending_risks||0)}</strong></div>`;
      const grobidOperation=data.operations?.grobid||{};
      const wasGrobidStarting=serverStartupActive;
      const grobidStarting=grobidOperation.state==='starting';
      serverStartupActive=grobidStarting;
      dependencyList.innerHTML=data.dependencies.map(item=>{const startLabel=item.dependency_id==='grobid'?(item.installed?'Start and verify local parser':'Download and verify local parser'):`Start installed ${item.label}`;const certifiedOnDemand=item.dependency_id==='grobid'&&data.grobid_on_demand&&item.installed&&item.certification_id;const showStart=item.can_start&&!certifiedOnDemand;const linkClass=item.dependency_id==='grobid'?'button-link secondary':'button-link';return `<div class="readiness-item"><span class="readiness-icon ${item.reachable||certifiedOnDemand?'ok':'warn'}">${item.reachable||certifiedOnDemand?'✓':'!'}</span><span style="flex:1"><strong>${escapeHtml(item.label)}</strong><br><span class="muted">${escapeHtml(item.detail)}</span><div class="status-actions">${showStart?`<button type="button" data-start="${escapeHtml(item.dependency_id)}">${escapeHtml(startLabel)}</button>`:''}${!item.reachable&&!certifiedOnDemand?`<a class="${linkClass}" target="_blank" rel="noopener noreferrer" href="${escapeHtml(item.action_url)}">${escapeHtml(item.action_label)}</a>`:''}</div></span></div>`;}).join('');
      dependencyList.querySelectorAll('[data-start]').forEach(button=>button.addEventListener('click',()=>startDependency(button.dataset.start)));
      if(grobidStarting){setSetupDisabled(true);renderGrobidProgress(grobidOperation);if(!startupPoll)startupPoll=setTimeout(()=>{startupPoll=null;load();},2000);}
      if(grobidOperation.state==='failed')showOperation('Pinned GROBID parser could not be started',grobidOperation.error||'Startup failed without a diagnostic.',true);
      if(wasGrobidStarting&&grobidOperation.state==='ready')renderGrobidProgress(grobidOperation);
      if(data.ready)showOperation('Local services are ready','Continue to Local Models to choose or download a reasoning profile.',false,!grobidProgress.hidden);
    }
    async function load(){setSetupDisabled(true);try{render(await requestJson('/api/setup/dependencies'));}catch(error){showOperation('Setup check failed',error.message,true);}finally{setSetupDisabled(setupRequestActive||serverStartupActive);}}
    async function startDependency(dependency){if(setupRequestActive||serverStartupActive){showOperation('Startup is already running','Wait for the current image download and full-text warmup. Repeated starts are intentionally blocked.');return;}setupRequestActive=true;setSetupDisabled(true);const labels={docker:'Docker Desktop',grobid:'local GROBID parser',ollama:'Ollama'};const label=labels[dependency]||dependency;const message=dependency==='grobid'?'Beginning the managed image, model-loading, and full-text verification sequence. Progress will appear below.':'Waiting for the local service health check.';showOperation(`Starting ${label}`,message);const started=Date.now();const progress=dependency==='grobid'?null:setInterval(()=>{const seconds=Math.round((Date.now()-started)/1000);showOperation(`Starting ${label}`,`${message} Elapsed: ${seconds}s.`);},1000);try{render(await requestJson(`/api/setup/dependencies/${encodeURIComponent(dependency)}/start`,{method:'POST'}));}catch(error){showOperation(`${label} could not be started`,error.message,true);}finally{if(progress)clearInterval(progress);setupRequestActive=false;setSetupDisabled(serverStartupActive);}}
    refresh.addEventListener('click',load);
    load();
    </script>
    """
    return shell("Setup", body)


def models_view() -> str:
    body = r"""
    <header class="page-intro">
      <p class="eyebrow">Local inference setup</p>
      <h1>Choose your reasoning engine</h1>
      <p class="muted">Every profile runs the same verified workflow with maximum reasoning. Larger profiles process wider batches; smaller profiles preserve the same safety rules through focused sequential passes.</p>
    </header>

    <section id="privacy-banner" class="card privacy-banner" aria-live="polite">
      <div class="privacy-mark">L</div>
      <div>
        <strong>Local-first boundary</strong>
        <p class="compact muted">Checking that models, prompts, papers, evidence, and answers remain on this device.</p>
      </div>
    </section>

    <section class="card">
      <div class="section-heading" style="margin-top:0">
        <div>
          <p class="eyebrow">This device</p>
          <h2 style="margin:.25rem 0">Hardware-aware setup</h2>
        </div>
        <button id="refresh-models" class="secondary" type="button">Refresh status</button>
      </div>
      <div id="hardware-summary" class="summary-grid" aria-live="polite">
        <div class="summary-item"><span class="muted">Status</span><strong>Inspecting hardware…</strong></div>
      </div>
    </section>

    <section class="card">
      <p class="eyebrow">Quick setup</p>
      <h2>How would you like to install?</h2>
      <div class="setup-grid">
        <article class="setup-choice">
          <span class="badge ok">Recommended</span>
          <h3>Best fit for this device</h3>
          <p class="muted">Install the highest safe profile detected for this machine and make it the default.</p>
          <button id="recommended-setup" type="button" disabled>Use recommended profile</button>
        </article>
        <article class="setup-choice">
          <span class="badge">Complete local pack</span>
          <h3>Keep every compatible option</h3>
          <p class="muted">Install all compatible profiles. You can switch later without changing previous evidence or answers.</p>
          <button id="complete-setup" class="secondary" type="button" disabled>Install compatible profiles</button>
        </article>
        <article class="setup-choice">
          <span class="badge">Custom</span>
          <h3>Choose individually</h3>
          <p class="muted">Use the profile cards below to install only what you want and add another model later.</p>
          <a class="button-link" href="#profile-list">Browse profiles</a>
        </article>
      </div>
    </section>

    <div class="section-heading" id="profile-list">
      <div>
        <p class="eyebrow">Available profiles</p>
        <h2 style="margin:.25rem 0">One application, three hardware tiers</h2>
      </div>
      <p class="muted compact">Installed does not mean certified. Candidate profiles remain clearly disclosed until the clean matrix passes.</p>
    </div>
    <section id="model-grid" class="model-grid" aria-live="polite">
      <article class="model-card"><p class="muted">Loading local model inventory…</p></article>
    </section>

    <section id="readiness-panel" class="card">
      <p class="eyebrow">Alpha readiness</p>
      <h2>What remains before regular use</h2>
      <p class="muted">Readiness combines model setup with the verified corpus, evaluation, provider, and certification gates.</p>
      <div id="readiness-list" class="readiness-list" aria-live="polite">
        <div class="readiness-item"><span class="readiness-icon">·</span><span>Checking readiness…</span></div>
      </div>
      <p><a href="/api/health/alpha">View complete machine-readable readiness report</a></p>
    </section>

    <section id="model-operation" class="card status-panel operation-panel" role="status" aria-live="polite" hidden>
      <span id="operation-badge" class="badge">working</span>
      <h2 id="operation-title">Updating local models</h2>
      <p id="operation-message" class="muted"></p>
    </section>

    <script>
    const modelGrid=document.querySelector('#model-grid');
    const hardwareSummary=document.querySelector('#hardware-summary');
    const privacyBanner=document.querySelector('#privacy-banner');
    const readinessList=document.querySelector('#readiness-list');
    const operationPanel=document.querySelector('#model-operation');
    const operationBadge=document.querySelector('#operation-badge');
    const operationTitle=document.querySelector('#operation-title');
    const operationMessage=document.querySelector('#operation-message');
    const recommendedButton=document.querySelector('#recommended-setup');
    const completeButton=document.querySelector('#complete-setup');
    const refreshButton=document.querySelector('#refresh-models');
    let inventory=null,operationActive=false;

    const profileCopy={
      'portable-8g-system-v1':'Designed for broad access. It uses smaller evidence batches and two focused extraction passes to preserve the full workflow.',
      'standard-16g-system-v1':'A balanced local profile with a larger context and moderate batching for capable laptops and desktops.',
      'workstation-32g-system-v1':'The widest local context and batches for strong workstations, while retaining the same verification and review rules.'
    };

    function escapeHtml(value){const element=document.createElement('div');element.textContent=String(value??'');return element.innerHTML;}
    function humanBytes(value){const bytes=Number(value||0);if(bytes>=1024**3)return `${(bytes/1024**3).toFixed(1)} GiB`;if(bytes>=1024**2)return `${(bytes/1024**2).toFixed(0)} MiB`;return `${bytes} B`;}
    function errorMessage(data){if(typeof data?.detail==='string')return data.detail;if(data?.detail?.message)return data.detail.message;return 'The local model operation failed.';}
    async function requestJson(url,options={}){const response=await fetch(url,{cache:'no-store',...options});let data={};try{data=await response.json();}catch(error){data={detail:`Unexpected response (${response.status})`};}if(!response.ok)throw new Error(errorMessage(data));return data;}
    function setOperation(kind,title,message){operationPanel.hidden=false;operationPanel.className=`card status-panel operation-panel ${kind==='success'?'success':kind==='failure'?'failure':''}`;operationBadge.className=`badge ${kind==='success'?'ok':kind==='failure'?'error':'warn'}`;operationBadge.textContent=kind;operationTitle.textContent=title;operationMessage.textContent=message;}
    function setBusy(busy){operationActive=busy;document.querySelectorAll('button').forEach(button=>{if(button.id!=='refresh-models'||busy)button.disabled=busy;});if(!busy&&inventory){recommendedButton.disabled=false;completeButton.disabled=false;refreshButton.disabled=false;}}

    function renderHardware(data){
      const recommended=data.profiles.find(item=>item.profile_id===data.recommended_profile_id);
      const compatible=data.profiles.filter(item=>item.compatible).length;
      hardwareSummary.innerHTML=`
        <div class="summary-item"><span class="muted">System memory</span><strong>${escapeHtml(humanBytes(data.hardware.total_system_memory_bytes))}</strong></div>
        <div class="summary-item"><span class="muted">Free model storage</span><strong>${escapeHtml(humanBytes(data.hardware.available_disk_bytes))}</strong></div>
        <div class="summary-item"><span class="muted">Compatible profiles</span><strong>${compatible} of ${data.profiles.length}</strong></div>
        <div class="summary-item"><span class="muted">Recommended</span><strong>${escapeHtml(recommended?.label||'Unavailable')}</strong></div>`;
      privacyBanner.className=`card privacy-banner ${data.local_only&&data.provider_reachable?'success':''}`;
      privacyBanner.querySelector('.privacy-mark').textContent=data.local_only?'L':'!';
      privacyBanner.querySelector('strong').textContent=data.local_only?'Local-only inference is enforced':'Local-only boundary is not enforced';
      privacyBanner.querySelector('p').textContent=data.local_only
        ? (data.provider_reachable?'Ollama is reachable on this device. Papers, prompts, evidence, and answers stay local.':'Local-only policy is enabled, but the local Ollama service is not reachable.')
        : 'Stop setup and enable the local-only policy before using private papers.';
    }

    function profileCard(profile,data){
      const recommended=profile.profile_id===data.recommended_profile_id;
      const classes=['model-card',recommended?'recommended':'',profile.selected?'selected':''].filter(Boolean).join(' ');
      const statusBadge=profile.selected?'<span class="badge ok">Active</span>':profile.installed?'<span class="badge ok">Installed</span>':'<span class="badge">Not installed</span>';
      const recommendation=recommended?'<span class="badge">Recommended here</span>':'';
      const compatibility=profile.compatible?'<span class="badge ok">Hardware compatible</span>':'<span class="badge error">Needs more memory</span>';
      const certification=profile.status==='certified'?'<span class="badge ok">Certified</span>':'<span class="badge warn">Candidate</span>';
      const selectButton=profile.installed&&!profile.selected&&profile.compatible?`<button type="button" data-action="select" data-profile="${escapeHtml(profile.profile_id)}">Make default</button>`:'';
      const installButton=!profile.installed&&profile.compatible?`<button type="button" data-action="install" data-profile="${escapeHtml(profile.profile_id)}">Download ${escapeHtml(humanBytes(profile.download_bytes))}</button>`:'';
      const removeButton=profile.installed&&!profile.selected?`<button type="button" class="danger-button" data-action="remove" data-profile="${escapeHtml(profile.profile_id)}">Remove</button>`:'';
      const activeNote=profile.selected?'<p class="ok compact"><strong>This profile will be used for new local generation work.</strong></p>':'';
      const digest=profile.installed_digest?`<p class="digest muted">Artifact ${escapeHtml(profile.installed_digest)}</p>`:'';
      return `<article class="${classes}">
        <div class="model-title"><div>${statusBadge}<h3>${escapeHtml(profile.label)}</h3></div>${recommendation}</div>
        <div class="status-actions" style="margin-top:.25rem">${compatibility}${certification}</div>
        <p class="model-copy muted">${escapeHtml(profileCopy[profile.profile_id]||'Local high-reasoning profile.')}</p>
        <div class="model-specs">
          <div class="model-spec"><small>Minimum memory</small><strong>${escapeHtml(humanBytes(profile.minimum_system_memory_bytes))}</strong></div>
          <div class="model-spec"><small>${profile.installed?'Installed size':'Download'}</small><strong>${escapeHtml(humanBytes(profile.installed_size||profile.download_bytes))}</strong></div>
          <div class="model-spec"><small>Working context</small><strong>${Number(profile.context_tokens).toLocaleString()} tokens</strong></div>
          <div class="model-spec"><small>Reasoning</small><strong>Maximum</strong></div>
        </div>
        <p class="compact"><strong>${escapeHtml(profile.model)}</strong></p>${activeNote}${digest}
        <div class="model-actions">${installButton}${selectButton}${removeButton}</div>
      </article>`;
    }

    function renderProfiles(data){
      modelGrid.innerHTML=data.profiles.map(profile=>profileCard(profile,data)).join('');
      modelGrid.querySelectorAll('[data-action]').forEach(button=>button.addEventListener('click',()=>runProfileAction(button.dataset.action,button.dataset.profile)));
    }

    function renderReadiness(data){
      const selectedCodes=new Set(['local_only_inference','local_model_profile','profile_hardware_compatible','profile_model_installed','maximum_reasoning','profile_certified']);
      const modelChecks=(data.checks||[]).filter(item=>selectedCodes.has(item.code));
      const otherBlockers=(data.blockers||[]).filter(item=>!selectedCodes.has(item.code));
      const rows=modelChecks.map(item=>`<div class="readiness-item"><span class="readiness-icon ${item.status==='passed'?'ok':'warn'}">${item.status==='passed'?'✓':'!'}</span><span><strong>${escapeHtml(item.code.replaceAll('_',' '))}</strong><br><span class="muted">${escapeHtml(item.detail)}</span></span></div>`);
      const review=data.active_corpus_review_summary||{};
      rows.push(`<div class="readiness-item"><span class="readiness-icon ${Number(review.pending||0)||Number(review.needs_review_evidence_objects||0)?'warn':'ok'}">${Number(review.pending||0)||Number(review.needs_review_evidence_objects||0)?'!':'✓'}</span><span><strong>Active library review boundary</strong><br><span class="muted">${Number(review.pending||0)} pending parser task(s), ${Number(review.needs_review_evidence_objects||0)} evidence object(s) needing review, ${Number(review.linked_pending_tasks||0)} linked task(s), and ${Number(review.unmaterialized_pending_risks||0)} unmaterialized risk(s). <a href="/review">Open Review</a>.</span></span></div>`);
      if(otherBlockers.length)rows.push(`<div class="readiness-item"><span class="readiness-icon warn">!</span><span><strong>${otherBlockers.length} corpus or evaluation gate${otherBlockers.length===1?'':'s'} remain</strong><br><span class="muted">Model setup can finish now. Upload, indexing, evaluation, or provider checks are tracked separately.</span></span></div>`);
      if(data.status==='ready')rows.unshift('<div class="readiness-item"><span class="readiness-icon ok">✓</span><span><strong>This device is ready for local alpha use.</strong></span></div>');
      readinessList.innerHTML=rows.join('')||'<div class="readiness-item"><span class="warn">!</span><span>No readiness details were returned.</span></div>';
    }

    async function loadState({quiet=false}={}){
      if(!quiet)setOperation('working','Checking local setup','Inspecting hardware, installed model artifacts, and alpha readiness.');
      try{
        inventory=await requestJson('/api/local-models');
        renderHardware(inventory);renderProfiles(inventory);
        const readiness=await requestJson('/api/health/alpha');
        renderReadiness(readiness);
        recommendedButton.disabled=operationActive;completeButton.disabled=operationActive;refreshButton.disabled=operationActive;
        if(!quiet){setOperation('success','Local setup inspected',`${inventory.profiles.filter(item=>item.installed).length} of ${inventory.profiles.length} profiles are installed.`);setTimeout(()=>{if(!operationActive)operationPanel.hidden=true;},2200);}
      }catch(error){setOperation('failure','Local setup could not be inspected',error.message);hardwareSummary.innerHTML='<div class="summary-item"><span class="error">Local provider unavailable</span><strong>Check Ollama</strong></div>';}
    }

    async function installProfile(profile){
      setOperation('working',`Downloading ${profile.label}`,`This ${humanBytes(profile.download_bytes)} model is downloaded directly to local model storage. The page will remain open until Ollama verifies it.`);
      await requestJson(`/api/local-models/${encodeURIComponent(profile.profile_id)}/install`,{method:'POST'});
      await loadState({quiet:true});
    }

    async function selectProfile(profile){
      if(!profile.installed)throw new Error('Install this profile before selecting it.');
      if(!profile.compatible)throw new Error('This device does not meet the profile memory floor.');
      await requestJson(`/api/local-models/${encodeURIComponent(profile.profile_id)}/select`,{method:'POST'});
      await loadState({quiet:true});
    }

    async function runProfileAction(action,profileId){
      if(operationActive)return;
      const profile=inventory.profiles.find(item=>item.profile_id===profileId);
      if(!profile)return;
      if(action==='remove'&&!confirm(`Remove ${profile.label} from this device? Papers, evidence, reviews, and prior answers will remain.`))return;
      setBusy(true);
      try{
        if(action==='install')await installProfile(profile);
        if(action==='select'){setOperation('working','Changing default profile',`New generation work will use ${profile.label}. Existing provenance will not change.`);await selectProfile(profile);}
        if(action==='remove'){setOperation('working',`Removing ${profile.label}`,'Only the inactive model artifact will be removed.');await requestJson(`/api/local-models/${encodeURIComponent(profile.profile_id)}`,{method:'DELETE'});await loadState({quiet:true});}
        setOperation('success','Local models updated',action==='select'?`${profile.label} is now the default for new work.`:`${profile.label} was updated successfully.`);
      }catch(error){setOperation('failure','Local model update failed',error.message);}
      finally{setBusy(false);}
    }

    recommendedButton.addEventListener('click',async()=>{
      if(operationActive||!inventory)return;
      const profile=inventory.profiles.find(item=>item.profile_id===inventory.recommended_profile_id);
      if(!profile)return;
      if(!profile.installed&&!confirm(`Download ${profile.label} (${humanBytes(profile.download_bytes)}) and make it the default?`))return;
      setBusy(true);
      try{if(!profile.installed)await installProfile(profile);const current=inventory.profiles.find(item=>item.profile_id===profile.profile_id);await selectProfile(current);setOperation('success','Recommended setup complete',`${profile.label} is ready for new local work.`);}
      catch(error){setOperation('failure','Recommended setup failed',error.message);}
      finally{setBusy(false);}
    });

    completeButton.addEventListener('click',async()=>{
      if(operationActive||!inventory)return;
      const missing=inventory.profiles.filter(item=>item.compatible&&!item.installed);
      const total=missing.reduce((sum,item)=>sum+Number(item.download_bytes||0),0);
      if(missing.length&&!confirm(`Download ${missing.length} compatible profile${missing.length===1?'':'s'} (${humanBytes(total)} total)?`))return;
      setBusy(true);
      try{
        for(const profile of missing)await installProfile(profile);
        const recommended=inventory.profiles.find(item=>item.profile_id===inventory.recommended_profile_id);
        if(recommended&&!recommended.selected)await selectProfile(recommended);
        setOperation('success','Complete local pack is ready','Every compatible profile is installed. The recommended profile is the default for new work.');
      }catch(error){setOperation('failure','Complete setup stopped',`${error.message} Completed downloads were preserved and can be resumed.`);}
      finally{setBusy(false);}
    });
    refreshButton.addEventListener('click',()=>{if(!operationActive)loadState();});
    loadState();
    </script>
    """
    return shell("Local Models", body)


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
        const reviewStatus=data.automatic_review?.status||data.reviewer_status||'not run',contextualSummary=data.trust_label==='contextual_atomic_ledger_summary',sourceSummary=contextualSummary||data.trust_label==='citation_bound_source_summary',badgeText=data.abstained?'safe abstention':contextualSummary?'contextual ledger summary':sourceSummary?'citation-bound source summary':data.verified?'ledger-reviewed answer':reviewStatus==='blocked'?'blocked answer':'answer needs review',badgeClass=(data.verified||sourceSummary)?'ok':'warn';
        panel.innerHTML=`<span class="badge ${{badgeClass}}">${{escapeHtml(badgeText)}}</span><h2>Answer</h2><p>${{escapeHtml(data.answer_text||'')}}</p>${{citations}}${{data.abstained&&suggestions?`<h3>Try asking</h3><div class="status-actions">${{suggestions}}</div>`:''}}<p class="muted">One-paper boundary · ${{escapeHtml(data.query_run_id)}} · reviewer ${{escapeHtml(reviewStatus)}}</p>`;
        if(corpusMode){{const meta=panel.querySelector('p.muted:last-of-type'),triple=data.retrieval?.triple_synthesis,adjudication=data.retrieval?.synthesis_adjudication,viewCount=Array.isArray(triple?.views)?triple.views.length:(triple?.accepted_candidate_count||0),adjudicationStatus=adjudication?.decision||adjudication?.status||'not run';if(meta)meta.textContent=`${{(data.papers||[]).length}} selected papers · ${{viewCount}}/3 deterministic evidence views · adjudication ${{adjudicationStatus}} · reviewer ${{reviewStatus}} · ${{data.query_run_id}}`;}}
        panel.querySelectorAll('.answer-suggestion').forEach(button=>button.addEventListener('click',()=>{{form.question.value=button.textContent;form.requestSubmit();}}));
        panel.querySelectorAll('.inline-evidence').forEach(details=>details.addEventListener('toggle',async()=>{{
          if(!details.open||details.dataset.loaded)return;details.dataset.loaded='loading';const content=details.querySelector('.inline-evidence-content');content.innerHTML='<p class="muted">Loading exact evidence…</p>';
          try{{const evidenceResponse=await fetch(`/api/evidence/${{encodeURIComponent(details.dataset.spanId)}}`,{{cache:'no-store'}}),evidence=await evidenceResponse.json();if(!evidenceResponse.ok)throw new Error(evidence.detail||'Evidence could not be loaded');const hasPage=evidence.page_start!==null&&evidence.page_start!==undefined,page=hasPage?Number(evidence.page_start):null,pdfUrl=hasPage?`/library/${{encodeURIComponent(evidence.paper_id)}}/pdf/view?page=${{page}}&evidence=${{encodeURIComponent(evidence.span_id)}}`:null,pageLabel=hasPage?`Page ${{page}}`:'Document-level; no page anchor',sourceAction=pdfUrl?`<p><a class="back-button" href="${{pdfUrl}}" target="_blank" rel="noopener">Open highlighted source</a></p>`:'<p class="muted">No PDF page action is available for this source.</p>';content.innerHTML=`<p><strong>${{escapeHtml(evidence.title)}}</strong> · ${{pageLabel}}${{evidence.section?` · ${{escapeHtml(evidence.section)}}`:''}}</p><blockquote>${{escapeHtml(evidence.quote_text)}}</blockquote><p class="muted">This is the exact stored source used for the answer above.</p>${{sourceAction}}`;details.dataset.loaded='true';}}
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
    const stages={{I0_validate:'Validate and register PDF',I1_parse:'Parse PDF with GROBID',I2_extract:'Prepare parser-grounded search',I3_verify:'Verify optional enriched claims',I6_activate:'Activate searchable paper'}};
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
    function runCard(run){{const current=run.run_id===currentRunId?' current':'';const title=run.title?`<br>${{escapeHtml(run.title)}}`:'';const retry=run.status==='failed'&&run.current_step==='I1_parse'?`<button type="button" class="secondary" onclick="retryParseRun('${{encodeURIComponent(run.run_id)}}',this)">Retry parse</button>`:'';const failure=run.error_message?`<p class="error"><code>${{escapeHtml(run.error_code||'unknown')}}</code><br>${{escapeHtml(run.error_message)}}</p><a href="/help?code=${{encodeURIComponent(run.error_code||'unknown')}}&run=${{encodeURIComponent(run.run_id)}}">What happened and how do I fix it?</a>${{retry}}`:'';return `<div class="card activity${{current}}"><b>${{escapeHtml(statusLabel(run))}}</b> &middot; ${{escapeHtml(stages[run.current_step]||run.current_step||'complete')}}${{title}}<br><span class="muted">${{escapeHtml(run.run_id)}}</span>${{failure}}</div>`;}}
    function addCancelAction(runId){{const cancel=document.createElement('button');cancel.type='button';cancel.className='secondary';cancel.textContent='Cancel ingestion';let armed=false;cancel.addEventListener('click',()=>{{if(!armed){{armed=true;cancel.className='danger-button';cancel.textContent='Confirm cancel';message.textContent='Confirm to stop after the current safe checkpoint. Completed active evidence will not be changed.';return;}}requestCancellation(runId,cancel);}});actions.appendChild(cancel);}}
    async function requestCancellation(runId,cancelButton){{cancelButton.disabled=true;cancelButton.textContent='Requesting cancellation…';try{{const response=await fetch(`/api/runs/${{encodeURIComponent(runId)}}/cancel`,{{method:'POST'}}),data=await response.json();if(!response.ok)throw new Error(data.detail||'Cancellation request failed');showStatus(data.status==='cancelled'?'success':'processing',data.status==='cancelled'?'Ingestion cancelled':'Cancellation requested',data.message,`Run <code>${{escapeHtml(runId)}}</code>`);setProgress(0,false);if(data.status==='cancelled'){{addResumeAction(runId);currentRunId=null;}}else{{currentRunId=runId;}}refreshActivity();}}catch(error){{showStatus('failure','Cancellation failed',error.message);setProgress(0,false);}}}}
    function addResumeAction(runId){{const resume=document.createElement('button');resume.type='button';resume.className='secondary';resume.textContent='Resume ingestion';resume.addEventListener('click',()=>resumeRun(runId,resume));actions.appendChild(resume);}}
    async function resumeRun(runId,resumeButton){{resumeButton.disabled=true;resumeButton.textContent='Resuming…';try{{const response=await fetch(`/api/runs/${{encodeURIComponent(runId)}}/resume`,{{method:'POST'}}),data=await response.json();if(!response.ok)throw new Error(data.detail||'Resume failed');currentRunId=runId;showStatus('processing','Ingestion requeued','Processing will resume from the last safe stage.',`Run <code>${{escapeHtml(runId)}}</code>`);refreshActivity();pollCurrentRun();}}catch(error){{showStatus('failure','Resume failed',error.message);setProgress(0,false);}}}}
    async function retryParseRun(runId,retryButton){{const decodedRunId=decodeURIComponent(runId);retryButton.disabled=true;retryButton.textContent='Retrying…';try{{const response=await fetch(`/api/runs/${{encodeURIComponent(decodedRunId)}}/retry-parse`,{{method:'POST'}}),data=await response.json();if(!response.ok)throw new Error(data.detail||'Parse retry failed');currentRunId=decodedRunId;showStatus('processing','Parse requeued','The registered PDF will be retried after the full-text parser readiness check.',`Run <code>${{escapeHtml(decodedRunId)}}</code>`);setProgress(100,true);refreshActivity();pollCurrentRun();}}catch(error){{showStatus('failure','Parse retry failed',error.message);setProgress(0,false);retryButton.disabled=false;retryButton.textContent='Retry parse';}}}}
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


def review_view(
    pending_items: list[dict[str, object]],
    *,
    parser_batches: list[dict[str, object]] | None = None,
    parser_summary: dict[str, object] | None = None,
) -> str:
    parser_batches = parser_batches or []
    parser_summary = parser_summary or {"pending": 0, "counts": {}}
    cards = ""
    for item in pending_items:
        evidence = "".join(
            f"<blockquote>{escape(str(span['quote_text']))}</blockquote>"
            f"<p>Page {escape(str(span['page_start']))} · "
            f"{escape(str(span.get('section') or 'unsectioned'))} · "
            f"{escape(str(span['source_kind']))} · "
            f"<a href='/library/{escape(str(item['paper_id']))}/pdf/view?page={int(span['page_start'])}&amp;evidence={escape(str(span['span_id']))}'>Open highlighted source</a></p>"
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
    parser_cards = ""
    for batch in parser_batches:
        batch_pages = batch.get("pages")
        pages = batch_pages if isinstance(batch_pages, list) else []
        page_links = " · ".join(
            f"<a href='/library/{escape(str(batch['paper_id']))}/pdf/view?page={page}'>page {page}</a>"
            for page in pages
            if isinstance(page, int)
        )
        parser_items = ""
        for item in batch.get("items", []):
            evidence_payload = item.get("evidence")
            evidence_map = (
                evidence_payload
                if isinstance(evidence_payload, dict)
                else {}
            )
            linked_payload = item.get("linked_evidence_objects")
            linked_objects = (
                linked_payload if isinstance(linked_payload, list) else []
            )
            edit_objects = ""
            for index, linked in enumerate(linked_objects):
                if not isinstance(linked, dict):
                    continue
                evidence_object_id = str(
                    linked.get("evidence_object_id") or ""
                )
                page_start = linked.get("page_start")
                source_link = (
                    f"<a href='/evidence/{escape(evidence_object_id)}' "
                    "target='_blank' rel='noopener'>Open exact source</a>"
                    if evidence_object_id
                    else "No exact source action is available."
                )
                card_title = str(
                    linked.get("card_title")
                    or linked.get("object_kind")
                    or "Evidence object"
                )
                if page_start is not None:
                    card_title += f" · page {int(page_start)}"
                canonical_payload = linked.get("canonical_payload")
                canonical_text = json.dumps(
                    (
                        canonical_payload
                        if isinstance(canonical_payload, dict)
                        else {}
                    ),
                    indent=2,
                    sort_keys=True,
                )
                edit_objects += f"""
                <fieldset class="parser-edit-object" data-edit-object="{escape(evidence_object_id)}">
                  <legend>
                    <label><input type="radio" name="edit_target" value="{escape(evidence_object_id)}" {"checked" if index == 0 else ""} style="width:auto"> {escape(card_title)}</label>
                  </legend>
                  <p>{source_link}</p>
                  <label>Corrected source text
                    <textarea class="edited-display-text" minlength="1" maxlength="12000">{escape(str(linked.get("display_text") or ""))}</textarea>
                  </label>
                  <details>
                    <summary>Advanced structured content</summary>
                    <p class="muted">Normally leave this unchanged. If the correction changes a number, operator, table cell, or formula structure, update the matching structured value too.</p>
                    <label>Structured JSON
                      <textarea class="edited-canonical-payload" spellcheck="false">{escape(canonical_text)}</textarea>
                    </label>
                  </details>
                </fieldset>
                """
            edit_panel = (
                f"""
                <details class="parser-edit-panel">
                  <summary>Correct this source object</summary>
                  <p class="muted">Choose the exact object you checked. The correction creates a new append-only human version; it never overwrites parser output.</p>
                  {edit_objects}
                </details>
                """
                if edit_objects
                else (
                    "<p class='muted'>This parser risk is not linked to a current "
                    "evidence object, so it can be accepted, resolved, or rejected "
                    "but not edited here.</p>"
                )
            )
            parser_items += f"""
            <article class="evidence-card parser-review-item" data-review-item-id="{escape(str(item["review_item_id"]))}">
              <div class="evidence-meta">
                <span class="badge warn">{escape(str(item["severity"]))}</span>
                <span class="badge">{escape(str(item["object_kind"]).replace("_", " "))}</span>
              </div>
              <h3>{escape(str(item["reason_code"]).replace("_", " ").title())}</h3>
              <p>{escape(str(item["recommended_action"]).replace("_", " "))}</p>
              <p class="muted">Object key: <code>{escape(str(item["object_key"]))}</code></p>
              <details><summary>Parser evidence and diagnostics</summary><pre>{escape(json.dumps(evidence_map, indent=2, sort_keys=True))}</pre></details>
              {edit_panel}
              <form class="parser-decision-form">
                <input type="hidden" name="reviewer" value="local_user">
                <input type="hidden" name="value_json" value="{{}}">
                <label><input type="checkbox" name="source_confirmed" style="width:auto"> I checked the exact source before accepting, resolving, or editing this item.</label>
                <div class="status-actions">
                  <button type="submit" data-decision="accepted">Accept source object</button>
                  {"<button class='secondary' type='submit' data-decision='edited'>Save checked correction</button>" if edit_objects else ""}
                  <button class="secondary" type="submit" data-decision="resolved">Resolve without change</button>
                  <button class="danger-button" type="submit" data-decision="rejected">Reject source object</button>
                </div>
              </form>
              <div class="review-result" role="status" aria-live="polite"></div>
            </article>
            """
        parser_cards += f"""
        <section class="card parser-review-batch">
          <div class="evidence-meta">
            <span class="badge warn">{escape(str(batch["highest_severity"]))}</span>
            <span class="badge">{int(batch["item_count"])} parser item(s)</span>
          </div>
          <h2>{escape(str(batch["title"]))}</h2>
          <p class="muted">Reasons: {escape(", ".join(str(value).replace("_", " ") for value in batch["reason_codes"]))}</p>
          <p>{page_links or "No verified page anchor is available for this batch."}</p>
          {parser_items}
        </section>
        """
    if not cards and not parser_cards:
        cards = (
            "<section class='card'><span class='badge ok'>clear</span>"
            "<h2>No evidence or claims need review</h2>"
            "<p class='muted'>Parser uncertainty and blocked claims appear here instead of being hidden.</p></section>"
        )
    parser_pending = int(parser_summary.get("pending", 0))
    needs_review_objects = int(
        parser_summary.get("needs_review_evidence_objects", 0)
    )
    linked_pending = int(parser_summary.get("linked_pending_tasks", 0))
    unmaterialized = int(
        parser_summary.get("unmaterialized_pending_risks", 0)
    )
    body = f"""
    <h1>Review evidence and claims</h1>
    <p class="muted">This queue combines parser uncertainty with blocked semantic claims. Decisions are append-only: accepting or rejecting never erases the original parser output.</p>
    <div class="summary-grid" aria-label="Active corpus review totals">
      <div class="summary-item"><span class="muted">Pending parser tasks</span><strong>{parser_pending}</strong></div>
      <div class="summary-item"><span class="muted">Evidence objects needing review</span><strong>{needs_review_objects}</strong></div>
      <div class="summary-item"><span class="muted">Linked pending tasks</span><strong>{linked_pending}</strong></div>
      <div class="summary-item"><span class="muted">Unmaterialized parser risks</span><strong>{unmaterialized}</strong></div>
    </div>
    <p><a class="back-button" href="/archive">Open Archive and decision log</a></p>
    <h2>Parser evidence needing review ({parser_pending})</h2>
    {parser_cards}
    <h2>Excluded claims needing review ({len(pending_items)})</h2>
    {cards}
    <script>
    function escapeHtml(value){{const element=document.createElement('div');element.textContent=String(value);return element.innerHTML;}}
    async function submitReview(form,url,workingLabel,button){{const container=form.closest('.review-item,.archive-item'),result=container.querySelector('.review-result'),buttons=form.querySelectorAll('button');buttons.forEach(item=>item.disabled=true);const originalLabel=button.textContent;button.textContent=workingLabel;try{{const response=await fetch(url,{{method:'POST',body:new FormData(form)}}),data=await response.json();if(!response.ok)throw new Error(data.detail?.message||data.detail||'Review action failed');window.location.reload();}}catch(error){{result.innerHTML=`<p class="error">${{escapeHtml(error.message)}}</p>`;buttons.forEach(item=>item.disabled=false);button.textContent=originalLabel;}}}}
    {REASON_CONTROLS_SCRIPT}
    document.querySelectorAll('.claim-decision-form').forEach(form=>form.addEventListener('submit',event=>{{event.preventDefault();const card=form.closest('.review-item'),action=event.submitter?.dataset.action;if(!prepareReason(form))return;if(action==='accept'&&!form.confirm.checked){{card.querySelector('.review-result').innerHTML='<p class="error">Confirm that you checked the original PDF before accepting.</p>';return;}}const rejecting=action==='reject',url=rejecting?`/api/reviews/claims/${{encodeURIComponent(card.dataset.claimId)}}/reject`:`/api/reviews/claims/${{encodeURIComponent(card.dataset.claimId)}}`;submitReview(form,url,rejecting?'Archiving…':'Recording review…',event.submitter);}}));
    document.querySelectorAll('.parser-decision-form').forEach(form=>form.addEventListener('submit',event=>{{event.preventDefault();const card=form.closest('.parser-review-item'),decision=event.submitter?.dataset.decision,result=card.querySelector('.review-result');if(decision!=='rejected'&&!form.source_confirmed.checked){{result.innerHTML='<p class="error">Confirm that you checked the exact source before accepting, resolving, or editing this parser item.</p>';return;}}const data=new FormData(form);data.set('decision',decision);if(decision==='edited'){{const selected=card.querySelector('input[name="edit_target"]:checked');if(!selected){{result.innerHTML='<p class="error">Choose the linked evidence object you corrected.</p>';return;}}const editor=[...card.querySelectorAll('[data-edit-object]')].find(item=>item.dataset.editObject===selected.value),displayText=editor?.querySelector('.edited-display-text')?.value.trim(),canonicalText=editor?.querySelector('.edited-canonical-payload')?.value||'{{}}';if(!displayText){{result.innerHTML='<p class="error">Corrected source text cannot be empty.</p>';return;}}let canonicalPayload;try{{canonicalPayload=JSON.parse(canonicalText);}}catch(error){{result.innerHTML='<p class="error">Structured content must be valid JSON.</p>';return;}}if(!canonicalPayload||Array.isArray(canonicalPayload)||typeof canonicalPayload!=='object'){{result.innerHTML='<p class="error">Structured content must be a JSON object.</p>';return;}}data.set('value_json',JSON.stringify({{evidence_object_id:selected.value,display_text:displayText,canonical_payload:canonicalPayload}}));}}const buttons=form.querySelectorAll('button'),button=event.submitter,original=button.textContent;buttons.forEach(item=>item.disabled=true);button.textContent='Recording decision…';fetch(`/api/parser-review/${{encodeURIComponent(card.dataset.reviewItemId)}}/decision`,{{method:'POST',body:data}}).then(async response=>{{const payload=await response.json();if(!response.ok)throw new Error(payload.detail?.message||payload.detail||'Parser review action failed');window.location.reload();}}).catch(error=>{{result.innerHTML=`<p class="error">${{escapeHtml(error.message)}}</p>`;buttons.forEach(item=>item.disabled=false);button.textContent=original;}});}}));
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


def library_view(
    papers: list[dict[str, object]],
    *,
    reset_scheduled: bool = False,
) -> str:
    cards = (
        "".join(
            f"<article class='card'><span class='badge {('ok' if p['status'] == 'active' else 'warn')}'>{escape(str(p['status']))}</span><h2><a class='paper-link' href='/library/{escape(str(p['paper_id']))}'>{escape(str(p['title']))}</a></h2><p class='muted'>{escape(str(p.get('doi') or 'No DOI'))}</p><small>{escape(str(p['paper_id']))}</small></article>"
            for p in papers
        )
        or "<p class='muted'>No papers registered.</p>"
    )
    reset_status = (
        "<section class='card status-panel success'><h2>Library reset scheduled</h2>"
        "<p>Close Verified Literature RAG completely and reopen it. The new "
        "library will be empty; downloaded models, logs, and explicit exports "
        "will remain.</p></section>"
        if reset_scheduled
        else ""
    )
    body = f"""
    <h1>Library</h1>{reset_status}<div class='grid'>{cards}</div>
    <section class="card status-panel failure">
      <p class="eyebrow">Danger zone</p>
      <h2>Reset library</h2>
      <p>This permanently removes all registered papers, PDFs, parses, evidence,
      reviews, query history, staged work, and search indexes on the next
      application launch. Downloaded models, logs, and explicit exports are
      preserved.</p>
      <form id="library-reset-form">
        <label>Type <strong>RESET LIBRARY</strong> to confirm
          <input name="confirmation" autocomplete="off" required>
        </label>
        <button class="danger-button" type="submit">Schedule library reset</button>
      </form>
      <p id="library-reset-result" class="muted" role="status" aria-live="polite"></p>
    </section>
    <script>
    const libraryScrollKey='library-scroll-position';
    if('scrollRestoration' in history)history.scrollRestoration='manual';
    function restoreLibraryScroll(){{const saved=sessionStorage.getItem(libraryScrollKey);if(saved!==null)requestAnimationFrame(()=>window.scrollTo(0,Number(saved)));}}
    document.querySelectorAll('.paper-link').forEach(link=>link.addEventListener('click',()=>sessionStorage.setItem(libraryScrollKey,String(window.scrollY))));
    window.addEventListener('pageshow',restoreLibraryScroll);restoreLibraryScroll();
    const resetForm=document.querySelector('#library-reset-form'),resetResult=document.querySelector('#library-reset-result');
    resetForm.addEventListener('submit',async event=>{{event.preventDefault();const button=resetForm.querySelector('button'),data=new FormData(resetForm);button.disabled=true;resetResult.className='muted';resetResult.textContent='Scheduling reset…';try{{const response=await fetch('/api/library/reset',{{method:'POST',body:data}}),payload=await response.json();if(!response.ok)throw new Error(payload.detail||'Library reset could not be scheduled.');resetResult.className='ok';resetResult.textContent='Reset scheduled. Close the application completely, then reopen it to create an empty library.';}}catch(error){{resetResult.className='error';resetResult.textContent=error.message;button.disabled=false;}}}});
    </script>
    """
    return shell("Library", body)


def pdf_page_view(
    *,
    paper_id: str,
    title: str,
    page: int,
    page_count: int,
    highlight: dict[str, object] | None = None,
) -> str:
    safe_paper_id = escape(paper_id)
    evidence_id = (
        escape(str(highlight["evidence_id"])) if highlight is not None else ""
    )

    def page_url(target_page: int) -> str:
        suffix = f"&amp;evidence={evidence_id}" if evidence_id else ""
        return f"/library/{safe_paper_id}/pdf/view?page={target_page}{suffix}"

    previous = (
        f'<a href="{page_url(page - 1)}">← Previous page</a>'
        if page > 1
        else ""
    )
    following = (
        f'<a href="{page_url(page + 1)}">Next page →</a>'
        if page < page_count
        else ""
    )
    overlays = ""
    highlight_status = ""
    highlight_controls = ""
    if highlight is not None:
        boxes = highlight.get("boxes")
        box_list = boxes if isinstance(boxes, list) else []
        overlays = "".join(
            (
                "<span class='evidence-highlight' tabindex='0' "
                "aria-label='Exact evidence region' "
                f"style='left:{float(box['left_percent']):.5f}%;"
                f"top:{float(box['top_percent']):.5f}%;"
                f"width:{float(box['width_percent']):.5f}%;"
                f"height:{float(box['height_percent']):.5f}%'></span>"
            )
            for box in box_list
            if isinstance(box, dict)
        )
        pages = highlight.get("pages")
        source_pages = pages if isinstance(pages, list) else []
        page_links = " ".join(
            f"<a href='{page_url(source_page)}'>page {source_page}</a>"
            for source_page in source_pages
            if isinstance(source_page, int)
        )
        if overlays:
            highlight_status = (
                "<p class='highlight-label' role='status'>"
                "Highlighted source region</p>"
                f"<p class='muted'>Evidence pages: {page_links}</p>"
            )
            highlight_controls = (
                "<button id='toggle-highlight' class='secondary' type='button' "
                "aria-pressed='true'>Hide highlight</button>"
            )
        else:
            page_hint = (
                f" Source pages: {page_links}." if page_links else ""
            )
            highlight_status = (
                "<p class='warn' role='status'><strong>Exact region unavailable "
                "on this page.</strong> No location has been estimated."
                f"{page_hint}</p>"
            )
    body = f"""
    <p><a href="/library/{safe_paper_id}">← {escape(title)}</a></p>
    <h1>{escape(title)}</h1>
    <section class="card">
      <div class="status-actions">{previous}<strong>Page {page} of {page_count}</strong>{following}</div>
      {highlight_status}
      <div class="status-actions">{highlight_controls}</div>
      <p><a href="/library/{safe_paper_id}/pdf?download=true">Download the original PDF</a></p>
      <div id="pdf-stage" class="pdf-stage">
        <img class="pdf-page" src="/library/{safe_paper_id}/pdf/pages/{page}.png" alt="{escape(title)}, page {page}">
        {overlays}
      </div>
    </section>
    <script>
    const toggle=document.querySelector('#toggle-highlight');
    if(toggle)toggle.addEventListener('click',()=>{{const visible=toggle.getAttribute('aria-pressed')==='true';document.querySelectorAll('.evidence-highlight').forEach(region=>region.hidden=visible);toggle.setAttribute('aria-pressed',String(!visible));toggle.textContent=visible?'Show highlight':'Hide highlight';}});
    const firstHighlight=document.querySelector('.evidence-highlight');
    if(firstHighlight)requestAnimationFrame(()=>firstHighlight.scrollIntoView({{block:'center'}}));
    </script>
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
    source_objects = result.get("evidence_objects") or []
    if source_objects:
        quality = result.get("evidence_quality") or {}
        filter_order = (
            "answer_eligible",
            "needs_review",
            "context_only",
            "bibliography",
            "excluded_fragment",
        )
        default_filter = next(
            (
                status
                for status in filter_order
                if int(quality.get(status, 0)) > 0
            ),
            "answer_eligible",
        )
        kind_counts: dict[str, int] = {}
        for source_item in source_objects:
            source_kind = str(source_item.get("object_kind") or "other")
            kind_counts[source_kind] = kind_counts.get(source_kind, 0) + 1
        kind_options = (
            f"<option value='all'>All object types ({len(source_objects)})</option>"
            + "".join(
                f"<option value='{escape(kind)}'>{escape(kind.replace('_', ' ').title())} ({count})</option>"
                for kind, count in sorted(kind_counts.items())
            )
        )
        filters = "".join(
            (
                f"<button class='secondary evidence-filter' type='button' "
                f"data-evidence-filter='{escape(status)}' "
                f"aria-pressed='{'true' if status == default_filter else 'false'}'>"
                f"{escape(status.replace('_', ' ').title())} "
                f"({int(quality.get(status, 0))})</button>"
            )
            for status in filter_order
            if quality.get(status, 0)
        )
        source_items = ""
        for item in source_objects:
            eligibility = str(item["answer_eligibility"])
            payload = item.get("canonical_payload")
            section_path = ""
            if isinstance(payload, dict):
                section_path = str(payload.get("section") or "").strip()
                structure = payload.get("structure")
                if not section_path and isinstance(structure, dict):
                    raw_path = structure.get("section_path")
                    if isinstance(raw_path, list):
                        section_path = " › ".join(
                            str(value).strip()
                            for value in raw_path
                            if str(value).strip()
                        )
            page_start = item.get("page_start")
            page_end = item.get("page_end")
            page_label = (
                (
                    f"Page {page_start}"
                    if page_start == page_end or page_end is None
                    else f"Pages {page_start}–{page_end}"
                )
                if page_start is not None
                else "Document-level; no page anchor"
            )
            description = (
                "<p><span class='badge'>Description · not evidence</span> "
                f"{escape(str(item['description']))}</p>"
                if item.get("description")
                else ""
            )
            source_action = (
                f"<a class='back-button' href='/library/{paper_id}/pdf/view?"
                f"page={int(page_start)}&amp;evidence="
                f"{escape(str(item['evidence_object_id']))}'>"
                "Open highlighted source</a>"
                if page_start is not None and item.get("bbox")
                else (
                    f"<a class='back-button' href='/library/{paper_id}/pdf/view?"
                    f"page={int(page_start)}&amp;evidence="
                    f"{escape(str(item['evidence_object_id']))}'>"
                    "Open source page</a>"
                    if page_start is not None
                    else "<span class='muted'>No PDF page action available</span>"
                )
            )
            review_badge = (
                "<span class='badge warn'>human review pending</span>"
                if eligibility == "needs_review"
                else ""
            )
            source_items += (
                f"<article class='evidence-card' data-evidence-eligibility='{escape(eligibility)}' "
                f"data-evidence-kind='{escape(str(item['object_kind']))}' "
                f"{'' if eligibility == default_filter else 'hidden'}>"
                "<div class='evidence-meta'>"
                f"<span class='badge ok'>{escape(str(item['verification_state']).replace('_', ' '))}</span>"
                f"<span class='badge {'ok' if eligibility == 'answer_eligible' else 'warn'}'>"
                f"{escape(eligibility.replace('_', ' '))}</span>"
                f"{review_badge}</div>"
                f"<h3>{escape(str(item['card_title']))}</h3>"
                f"{description}"
                f"<p class='muted'>{escape(str(item['object_kind']).title())} · "
                f"{escape(section_path or 'Unsectioned')} · {escape(page_label)}</p>"
                "<details><summary>Exact source text</summary>"
                f"<blockquote>{escape(str(item['display_text']))}</blockquote></details>"
                "<div class='status-actions'>"
                f"{source_action}"
                f"<a class='evidence-link back-button' href='/evidence/{escape(str(item['evidence_object_id']))}'>"
                "Inspect provenance</a></div></article>"
            )
        sections += (
            "<section class='card'><h2>Source evidence</h2>"
            "<p class='muted'>These objects were checked for fidelity to the "
            "immutable parse. Source fidelity, answer eligibility, and "
            "scientific validity are separate concepts.</p>"
            f"<div class='evidence-filters' aria-label='Evidence filters'>{filters}</div>"
            "<label for='evidence-kind-filter'>Object type</label>"
            f"<select id='evidence-kind-filter'>{kind_options}</select>"
            f"{source_items}</section>"
        )
    summary = escape(
        str(
            extraction.get("navigation_summary")
            or (
                "No source-validated navigation description is available. "
                "Use the evidence labels and exact excerpts below."
            )
        )
    )
    removal = """
    <section class="card status-panel failure">
      <p class="eyebrow">Danger zone</p>
      <h2>Remove this paper</h2>
      <p>This immediately removes the paper from the library, review surfaces,
      and all future single- and multi-paper searches. Its audit history is
      retained for integrity, and the search index is rebuilt without it.
      Re-uploading the same PDF starts a fresh processing run.</p>
      <form id="paper-removal-form">
        <label>Type <strong>REMOVE PAPER</strong> to confirm
          <input name="confirmation" autocomplete="off" required>
        </label>
        <button class="danger-button" type="submit">Remove this paper</button>
      </form>
      <p id="paper-removal-result" class="muted" role="status" aria-live="polite"></p>
    </section>
    """
    body = f"""
    <p><a class="back-button" href="/library">← Back to library</a></p>
    <h1>{escape(str(paper["title"]))}</h1><p class='muted'>{escape(", ".join(paper["authors"]))}</p>
    <div class='card'><span class='badge warn'>Not evidence</span><h2>Navigation summary</h2><p>{summary}</p></div>{sections}{removal}
    <script>
    const paperScrollKey='paper-scroll-position:{paper_id}';
    if('scrollRestoration' in history)history.scrollRestoration='manual';
    function restorePaperScroll(){{const saved=sessionStorage.getItem(paperScrollKey);if(saved!==null)requestAnimationFrame(()=>window.scrollTo(0,Number(saved)));}}
    document.querySelectorAll('.evidence-link').forEach(link=>link.addEventListener('click',()=>sessionStorage.setItem(paperScrollKey,String(window.scrollY))));
    const evidenceKindFilter=document.querySelector('#evidence-kind-filter');
    function applyEvidenceFilters(){{const selected=document.querySelector('.evidence-filter[aria-pressed=true]')?.dataset.evidenceFilter,kind=evidenceKindFilter?.value||'all';document.querySelectorAll('.evidence-card').forEach(card=>card.hidden=card.dataset.evidenceEligibility!==selected||(kind!=='all'&&card.dataset.evidenceKind!==kind));}}
    document.querySelectorAll('.evidence-filter').forEach(button=>button.addEventListener('click',()=>{{document.querySelectorAll('.evidence-filter').forEach(item=>item.setAttribute('aria-pressed',String(item===button)));applyEvidenceFilters();}}));
    if(evidenceKindFilter)evidenceKindFilter.addEventListener('change',applyEvidenceFilters);
    const removalForm=document.querySelector('#paper-removal-form'),removalResult=document.querySelector('#paper-removal-result');
    removalForm.addEventListener('submit',async event=>{{event.preventDefault();const button=removalForm.querySelector('button'),data=new FormData(removalForm);button.disabled=true;removalResult.className='muted';removalResult.textContent='Removing paper…';try{{const response=await fetch('/api/library/{paper_id}/remove',{{method:'POST',body:data}}),payload=await response.json();if(!response.ok)throw new Error(payload.detail||'Paper could not be removed.');window.location.assign('/library');}}catch(error){{removalResult.className='error';removalResult.textContent=error.message;button.disabled=false;}}}});
    window.addEventListener('pageshow',restorePaperScroll);restorePaperScroll();
    </script>
    """
    return shell(str(paper["title"]), body)


def evidence_view(item: dict[str, object]) -> str:
    boxes = escape(str(item["bbox"]))
    source_object = str(item["span_id"]).startswith("eo-")
    title = "Accepted source object" if source_object else "Curated claim"
    quote_title = (
        "Source-faithful parser content" if source_object else "Verbatim evidence"
    )
    identity_title = "Evidence object" if source_object else "Claim"
    page_start = item.get("page_start")
    page_label = (
        f"Page {int(page_start)}"
        if page_start is not None
        else "Document-level; no page anchor"
    )
    if page_start is not None:
        evidence_parameter = (
            f"&amp;evidence={escape(str(item['span_id']))}"
            if item.get("bbox")
            else ""
        )
        link_label = (
            "Open and highlight the exact source region"
            if evidence_parameter
            else "Open the original PDF at this page"
        )
        source_link = (
            "<p><a href='/library/"
            f"{escape(str(item['paper_id']))}/pdf/view?page={int(page_start)}"
            f"{evidence_parameter}'>{link_label}</a></p>"
        )
    else:
        source_link = (
            "<p class='muted'>No PDF page action is shown because this object "
            "does not have a verified page anchor.</p>"
        )
    presentation = ""
    if source_object:
        eligibility = str(item.get("answer_eligibility") or "needs_review")
        card_title = str(item.get("card_title") or "Source evidence")
        presentation = (
            f"<h2>{escape(card_title)}</h2>"
            f"<p><span class='badge {'ok' if eligibility == 'answer_eligible' else 'warn'}'>"
            f"{escape(eligibility.replace('_', ' '))}</span></p>"
            "<p class='muted'>This label is navigation metadata. The exact "
            "source content below remains the evidence.</p>"
        )
    body = f"""
    <p><a class="back-button" href="/library/{escape(str(item["paper_id"]))}">← Back to paper</a></p><h1>Evidence inspector</h1>
    <div class="card"><span class="badge ok">{escape(str(item["verification_status"]).replace("_", " "))}</span>{presentation}<h2>{title}</h2><p>{escape(str(item["claim_text"]))}</p><h2>{quote_title}</h2><blockquote>{escape(str(item["quote_text"]))}</blockquote><p>{escape(str(item["title"]))} · {escape(page_label)} · {escape(str(item.get("section") or "unsectioned"))}</p>{source_link}<details class="help-item"><summary>Technical source anchor</summary><p class="muted">Source coordinates: {boxes}</p><p class="muted">Coordinates are retained for exact anchoring, fidelity checks, and review. Source fidelity confirms correspondence to the paper; it does not assess scientific validity.</p></details></div>
    <div class="card"><h2>Provenance</h2><p>{identity_title}: <code>{escape(str(item["claim_id"]))}</code><br>Source locator: <code>{escape(str(item["span_id"]))}</code><br>Extraction: <code>{escape(str(item["extraction_id"]))}</code><br>Parse: <code>{escape(str(item["parse_id"]))}</code><br>Config: <code>{escape(str(item["model_config_version"]))}</code></p></div>
    """
    return shell("Evidence", body)
