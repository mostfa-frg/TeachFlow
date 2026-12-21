(function () {
  "use strict";

  const TOKEN_KEY = "teachflow_admin_token";
  const $ = (id) => document.getElementById(id);
  const state = { data: null, loading: false };

  function esc(value) {
    return String(value ?? "").replace(/[&<>"']/g, (ch) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
    })[ch]);
  }

  function num(value, digits = 3, suffix = "") {
    if (value === null || value === undefined || Number.isNaN(Number(value))) return "—";
    return Number(value).toFixed(digits).replace(/\.?0+$/, "") + suffix;
  }

  function pct(value) {
    if (value === null || value === undefined || Number.isNaN(Number(value))) return "—";
    return (Number(value) * 100).toFixed(1).replace(/\.0$/, "") + "%";
  }

  function ms(value) {
    if (value === null || value === undefined || Number.isNaN(Number(value))) return "—";
    return Math.round(Number(value)) + " ms";
  }

  function tokenValue(value) {
    if (value === null || value === undefined) return "—";
    return Number(value).toLocaleString();
  }

  function money(cost) {
    if (!cost || cost.amount === null || cost.amount === undefined) return "—";
    const amount = "$" + Number(cost.amount).toFixed(4);
    return cost.complete ? amount : amount + " (partial)";
  }

  function card(label, value, hint = "") {
    return `<div class="card"><div class="label">${esc(label)}</div><div class="value">${esc(value)}</div>${hint ? `<div class="hint">${esc(hint)}</div>` : ""}</div>`;
  }

  function kvRow(label, value) {
    return `<div><dt>${esc(label)}</dt><dd>${value}</dd></div>`;
  }

  function emptyNote(text) {
    return `<div class="notice info" style="margin:0">${esc(text)}</div>`;
  }

  function renderLive(live) {
    const agent = live.agent || {};
    const provider = live.provider || {};
    const retrieval = live.retrieval || {};
    const generation = live.generation || {};
    const system = live.system || {};
    const ingestion = system.ingestion || {};
    const indexing = system.indexing || {};
    const rerank = system.rerank || {};
    const approval = agent.human_approval || {};
    const tokenStats = provider.tokens || {};

    const summaryCards = [
      card("Recorded runs", tokenValue(live.recorded_runs), live.has_data ? "matching filters" : "no runs in this filter"),
      card("Workflow success", pct(agent.success_rate), `${tokenValue(agent.successful_runs)} ok · ${tokenValue(agent.failed_runs)} failed`),
      card("Avg execution", ms(agent.avg_execution_time_ms), `p95 ${ms(agent.p95_execution_time_ms)}`),
      card("Retry rate", pct(agent.retry_rate), `avg ${num(agent.avg_retry_attempts, 2)} retries/run`),
      card("Fallback rate", pct(provider.fallback_rate), `${tokenValue(provider.fallback_runs)} fallback runs`),
      card("Recorded tokens", tokenValue(tokenStats.total), tokenStats.recorded_runs ? `${tokenValue(tokenStats.recorded_runs)} runs with usage` : "no usage recorded"),
      card("Retrieval samples", tokenValue(retrieval.samples), retrieval.recorded ? "from live traces" : "no retrieval telemetry"),
      card("Estimated cost", money(provider.estimated_cost), provider.estimated_cost_available ? "blended pricing" : "pricing not configured"),
    ].join("");

    const retrievalPanel = retrieval.recorded ? `
      <dl class="kv">
        ${kvRow("Avg selected chunks", num(retrieval.avg_selected, 2))}
        ${kvRow("Avg retrieval latency", ms(retrieval.avg_latency_ms))}
        ${kvRow("p95 retrieval latency", ms(retrieval.p95_latency_ms))}
        ${kvRow("Avg confidence score", num(retrieval.avg_confidence_score, 3))}
        ${kvRow("Cache hit rate", pct(retrieval.cache_hit_rate))}
        ${kvRow("Low-confidence refinements", tokenValue(retrieval.refinement_attempts))}
      </dl>
      <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:12px">
        ${Object.entries(retrieval.strategies || {}).map(([k, v]) => `<span class="badge">${esc(k)}: ${esc(v)}</span>`).join("") || '<span class="muted small">No strategies recorded</span>'}
      </div>
      <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:8px">
        ${Object.entries(retrieval.confidence_levels || {}).map(([k, v]) => `<span class="badge ${k === "high" ? "sage" : k === "medium" ? "lav" : k === "low" ? "terra" : ""}">confidence ${esc(k)}: ${esc(v)}</span>`).join("")}
      </div>` : emptyNote("No live retrieval telemetry recorded for the selected runs.");

    const generationPanel = `
      <dl class="kv">
        ${kvRow("Total runs", tokenValue(generation.total_runs))}
        ${kvRow("Unavailable outputs", tokenValue(generation.unavailable_runs))}
        ${kvRow("Insufficient evidence", tokenValue(generation.insufficient_runs))}
        ${kvRow("Avg tokens", num(generation.avg_tokens, 1))}
        ${kvRow("Avg latency", ms(generation.avg_latency_ms))}
        ${kvRow("Faithfulness / relevance", "—")}
        ${kvRow("Citation correctness", "—")}
        ${kvRow("Structured validity", "—")}
      </dl>
      <p class="small muted" style="margin:12px 0 0">${esc(generation.note || "")}</p>`;

    const nodeRows = Object.entries(agent.nodes || {}).map(([name, stat]) => `
      <tr><td>${esc(name)}</td><td class="num">${esc(stat.runs)}</td><td class="num">${esc(stat.failures)}</td><td class="num">${pct(stat.failure_rate)}</td></tr>`).join("");
    const workflowRows = Object.entries(agent.workflows || {}).map(([name, stat]) => `
      <tr><td>${esc(name)}</td><td class="num">${esc(stat.runs)}</td><td class="num">${pct(stat.success_rate)}</td><td class="num">${esc(stat.retry_attempts)}</td><td class="num">${ms(stat.avg_execution_time_ms)}</td></tr>`).join("");
    const agentPanel = `
      <dl class="kv">
        ${kvRow("Runs", tokenValue(agent.total_runs))}
        ${kvRow("Success rate", pct(agent.success_rate))}
        ${kvRow("Node runs", tokenValue(agent.steps))}
        ${kvRow("Node failure rate", pct(agent.node_failure_rate))}
        ${kvRow("Approved decisions", tokenValue(approval.approved))}
        ${kvRow("Rejected decisions", tokenValue(approval.rejected))}
        ${kvRow("Human approval rate", pct(approval.approval_rate))}
        ${kvRow("Avg retries per run", num(agent.avg_retry_attempts, 2))}
      </dl>
      ${agent.steps ? `<div class="table-wrap" style="margin-top:12px"><table><thead><tr><th>Workflow</th><th class="num">Runs</th><th class="num">Success</th><th class="num">Retries</th><th class="num">Avg time</th></tr></thead><tbody>${workflowRows}</tbody></table></div>` : emptyNote("No workflow runs recorded for this filter.")}
      ${nodeRows ? `<div class="table-wrap" style="margin-top:12px"><table><thead><tr><th>Node</th><th class="num">Runs</th><th class="num">Failures</th><th class="num">Failure rate</th></tr></thead><tbody>${nodeRows}</tbody></table></div>` : ""}`;

    const providerRows = Object.entries(provider.usage_counts || {}).map(([name, count]) => `
      <tr><td>${esc(name)}</td><td class="num">${esc(count)}</td><td class="num">${pct(provider.total_runs ? count / provider.total_runs : null)}</td></tr>`).join("");
    const latency = provider.latency_ms || {};
    const providerPanel = `
      <dl class="kv">
        ${kvRow("Provider usage", tokenValue(provider.total_runs))}
        ${kvRow("Fallback runs", tokenValue(provider.fallback_runs))}
        ${kvRow("Failure rate", pct(provider.failure_rate))}
        ${kvRow("Avg latency", ms(latency.mean_ms))}
        ${kvRow("p95 latency", ms(latency.p95_ms))}
        ${kvRow("Tokens recorded", tokenValue(tokenStats.total))}
        ${kvRow("Estimated cost", money(provider.estimated_cost))}
        ${kvRow("Models used", Object.keys(live.options?.models || []).length)}
      </dl>
      ${providerRows ? `<div class="table-wrap" style="margin-top:12px"><table><thead><tr><th>Provider</th><th class="num">Runs</th><th class="num">Share</th></tr></thead><tbody>${providerRows}</tbody></table></div>` : ""}
      ${provider.estimated_cost_note ? `<p class="small muted" style="margin:10px 0 0">${esc(provider.estimated_cost_note)}</p>` : ""}`;

    const systemPanel = `
      <dl class="kv">
        ${kvRow("Materials ingested", tokenValue(ingestion.materials))}
        ${kvRow("Ingestion success", pct(ingestion.success_rate))}
        ${kvRow("Processed / partial", `${tokenValue((ingestion.statuses || {}).processed)} / ${tokenValue((ingestion.statuses || {}).partial)}`)}
        ${kvRow("Failed ingestions", tokenValue((ingestion.statuses || {}).failed))}
        ${kvRow("Bulk index operations", tokenValue(indexing.operations))}
        ${kvRow("Index completed / failed", `${tokenValue(indexing.completed)} / ${tokenValue(indexing.failed)}`)}
        ${kvRow("Avg index duration", ms(indexing.avg_duration_ms))}
        ${kvRow("Rerank samples", tokenValue(rerank.samples))}
        ${kvRow("Avg rerank latency", ms(rerank.avg_latency_ms))}
        ${kvRow("Embedding latency", "—")}
      </dl>
      <p class="small muted" style="margin:12px 0 0">${esc(system.embedding_note || "")}</p>`;

    return `
      <section aria-labelledby="live-title">
        <div class="panel live-panel" style="padding:16px 18px">
          <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap">
            <span class="badge sage">Live operational metrics</span>
            <span class="small muted">${esc(live.note || "")}</span>
          </div>
        </div>
        <div class="cards" style="margin-top:14px">${summaryCards}</div>
        <div class="grid-2">
          <article class="panel subcard" id="retrieval-live"><h3>Retrieval Evaluation</h3><p class="desc">Adaptive routing, confidence and caching recorded during real requests.</p>${retrievalPanel}</article>
          <article class="panel subcard" id="generation-live"><h3>Generation Evaluation</h3><p class="desc">Operational generation signals; quality grades come from evaluation runs.</p>${generationPanel}</article>
        </div>
        <article class="panel subcard" id="agent-live" style="margin-top:14px"><h3>Agent Evaluation</h3><p class="desc">Workflow completion, node failures, retry behaviour and instructor decisions.</p>${agentPanel}</article>
        <div class="grid-2">
          <article class="panel subcard" id="provider-live"><h3>Provider Evaluation</h3><p class="desc">Primary vs fallback usage, latency, tokens and estimated cost where pricing data exists.</p>${providerPanel}</article>
          <article class="panel subcard" id="system-live"><h3>System Evaluation</h3><p class="desc">Material ingestion, bulk indexing operations, retrieval and reranking performance.</p>${systemPanel}</article>
        </div>
      </section>`;
  }

  function renderOffline(offline) {
    if (!offline || !offline.available) {
      return `
        <div class="panel offline-panel subcard" id="offline-evaluation">
          <h3>Offline Evaluation</h3>
          <p class="desc">Separate deterministic evaluation results generated by the evaluation script.</p>
          ${emptyNote((offline && offline.reason) || "Offline evaluation results are not available yet.")}
        </div>`;
    }
    const report = offline.report || {};
    const retrieval = report.retrieval || {};
    const variants = retrieval.variants || {};
    const variantRows = Object.entries(variants).map(([name, data]) => {
      const m = data.metrics || {};
      const l = data.latency_ms || {};
      return `<tr><td>${esc(name)}</td><td class="num">${esc(m.precision_at_k ?? "—")}</td><td class="num">${esc(m.recall_at_k ?? "—")}</td><td class="num">${esc(m.mrr ?? "—")}</td><td class="num">${esc(m.ndcg_at_k ?? "—")}</td><td class="num">${esc(m.status_accuracy ?? "—")}</td><td class="num">${esc(m.isolation_violations ?? "—")}</td><td class="num">${esc(l.mean_ms ?? "—")}</td><td class="num">${esc(l.p95_ms ?? "—")}</td></tr>`;
    }).join("");
    const guardrails = report.guardrails || {};
    const guardSummary = guardrails.summary || {};
    const workflows = report.workflows || {};
    const workflowSummary = workflows.summary || {};
    const workflowRows = (workflows.cases || []).map((item) => `
      <tr><td>${esc(item.name)}</td><td><span class="pill ${item.passed ? "ok" : "bad"}">${item.passed ? "passed" : "failed"}</span></td><td>${esc(item.detail || "")}</td></tr>`).join("");
    const generation = report.generation || {};
    const embedding = retrieval.embedding || {};
    const env = report.environment || {};
    const enhancements = report.enhancements || null;
    const enhancementRows = enhancements ? Object.entries(enhancements.variants || {}).map(([name, data]) => {
      const m = data.metrics || {};
      const lat = data.latency_ms || {};
      const ctx = data.context || {};
      return `<tr><td>${esc(name)}</td><td class="num">${esc(m.precision_at_k ?? "—")}</td><td class="num">${esc(m.recall_at_k ?? "—")}</td><td class="num">${esc(m.mrr ?? "—")}</td><td class="num">${esc(m.ndcg_at_k ?? "—")}</td><td class="num">${esc(lat.mean_ms ?? "—")}</td><td class="num">${esc(ctx.avg_output_tokens ?? "—")}</td><td class="num">${esc(ctx.token_ratio ?? "—")}</td></tr>`;
    }).join("") : "";
    const comp = enhancements?.compression;
    const enhancementSection = enhancements ? `
        <div class="section-head" style="margin-top:18px"><h2 style="font-size:15px">Adaptive retrieval, compression, rewriting and confidence (offline)</h2></div>
        <div class="table-wrap"><table><thead><tr><th>Enhanced variant</th><th class="num">Precision@K</th><th class="num">Recall@K</th><th class="num">MRR</th><th class="num">nDCG@K</th><th class="num">Mean ms</th><th class="num">Avg context tokens</th><th class="num">Token ratio</th></tr></thead><tbody>${enhancementRows || '<tr><td colspan="8">No enhanced variants recorded</td></tr>'}</tbody></table></div>
        <div class="cards" style="margin-top:12px">
          ${card("Query optimization checks", pct(enhancements.query_optimization?.summary?.pass_rate), `${tokenValue(enhancements.query_optimization?.summary?.passed)} / ${tokenValue(enhancements.query_optimization?.summary?.cases)} deterministic cases`)}
          ${card("Confidence classification", pct(enhancements.confidence?.summary?.pass_rate), `${tokenValue(enhancements.confidence?.summary?.passed)} / ${tokenValue(enhancements.confidence?.summary?.cases)} cases · not calibrated`)}
          ${card("Compression check", comp ? (comp.passed ? "passed" : "failed") : "—", comp ? `${esc(comp.input_tokens)} → ${esc(comp.output_tokens)} tokens (${esc(comp.token_ratio)})` : "")}
          ${card("Query cache", pct(enhancements.cache?.hit_rate), `${tokenValue(enhancements.cache?.hits)} / ${tokenValue(enhancements.cache?.queries)} repeat queries hit`)}
        </div>` : "";
    return `
      <div class="panel offline-panel" id="offline-evaluation">
        <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:12px">
          <span class="badge lav">Offline evaluation · separate from live metrics</span>
          <span class="small muted">Generated ${esc(offline.generated_at || env.generated_at || "unknown")} · source: evaluation script</span>
        </div>
        <div class="cards">
          ${card("Embedding identity", embedding.identity || "—", `backend ${embedding.backend || "—"}`)}
          ${card("Retrieval queries", tokenValue((retrieval.dataset || {}).queries), `${tokenValue((retrieval.dataset || {}).documents)} fixture chunks`)}
          ${card("Guardrail pass rate", pct(guardSummary.pass_rate), `${tokenValue(guardSummary.passed)} / ${tokenValue(guardSummary.cases)} cases`)}
          ${card("Workflow pass rate", pct(workflowSummary.pass_rate), `${tokenValue(workflowSummary.passed)} / ${tokenValue(workflowSummary.cases)} cases`)}
          ${card("Generation eval", String(generation.status || "not_run").replace("_", " "), generation.reason || "live generation requires a provider")}
        </div>
        <div class="section-head" style="margin-top:20px"><h2 style="font-size:15px">Retrieval variants (offline)</h2></div>
        <div class="table-wrap"><table><thead><tr><th>Variant</th><th class="num">Precision@K</th><th class="num">Recall@K</th><th class="num">MRR</th><th class="num">nDCG@K</th><th class="num">Status accuracy</th><th class="num">Isolation violations</th><th class="num">Mean ms</th><th class="num">p95 ms</th></tr></thead><tbody>${variantRows || '<tr><td colspan="9">No variants recorded</td></tr>'}</tbody></table></div>
        ${enhancementSection}
        <div class="grid-2">
          <div>
            <div class="section-head" style="margin-top:18px"><h2 style="font-size:15px">Workflow checks</h2></div>
            <div class="table-wrap"><table><thead><tr><th>Case</th><th>Status</th><th>Detail</th></tr></thead><tbody>${workflowRows || '<tr><td colspan="3">No workflow cases recorded</td></tr>'}</tbody></table></div>
          </div>
          <div>
            <div class="section-head" style="margin-top:18px"><h2 style="font-size:15px">Environment</h2></div>
            <dl class="kv">
              ${kvRow("Chunking strategy", esc(env.chunking_strategy || "—"))}
              ${kvRow("Embedding setting", esc(env.embedding_model_setting || "—"))}
              ${kvRow("LLM configured", env.llm_configured ? "yes" : "no")}
              ${kvRow("Generated at", esc(env.generated_at || "—"))}
            </dl>
          </div>
        </div>
      </div>`;
  }

  function fillSelect(id, values, current) {
    const select = $(id);
    const first = select.options[0].outerHTML;
    select.innerHTML = first + values.map((value) => `<option value="${esc(value)}">${esc(value)}</option>`).join("");
    if (current && values.includes(current)) select.value = current;
  }

  function render(data) {
    state.data = data;
    const live = data.live_operational_metrics || {};
    const options = live.options || {};
    fillSelect("workflow", options.workflows || [], live.filters?.workflow || "");
    fillSelect("provider", options.providers || [], live.filters?.provider || "");
    fillSelect("model", options.models || [], live.filters?.model || "");
    $("dashboard").innerHTML = `
      ${renderLive(live)}
      <div class="separator">Offline evaluation results</div>
      ${renderOffline(data.offline_evaluation)}`;
    $("dashboard").classList.remove("hide");
    $("loading").classList.add("hide");
  }

  function showMessage(text, kind = "info") {
    const box = $("message");
    box.className = "notice " + kind;
    box.textContent = text;
    box.classList.toggle("hide", !text);
  }

  async function load() {
    if (state.loading) return;
    state.loading = true;
    $("refreshBtn").disabled = true;
    $("loading").classList.remove("hide");
    showMessage("");
    const params = new URLSearchParams();
    for (const [id, key] of [["dateFrom", "date_from"], ["dateTo", "date_to"], ["workflow", "workflow"], ["provider", "provider"], ["model", "model"]]) {
      if ($(id).value) params.set(key, $(id).value);
    }
    const headers = { Accept: "application/json" };
    const token = $("adminToken").value.trim();
    if (token) headers["X-TeachFlow-Admin-Token"] = token;
    try {
      const response = await fetch("/api/v1/ai/evaluation/dashboard" + (params.toString() ? "?" + params.toString() : ""), { headers });
      let payload = null;
      try { payload = await response.json(); } catch (_) { payload = null; }
      if (!response.ok) {
        const message = payload?.error?.message || payload?.detail || `Dashboard request failed (${response.status}).`;
        if (response.status === 403) showMessage(message + " Enter the configured admin token above and press “Use token”.", "warn");
        else showMessage(message, "warn");
        if (!state.data) $("loading").classList.add("hide");
        return;
      }
      render(payload);
    } catch (error) {
      showMessage("The evaluation dashboard could not reach the TeachFlow API. Check that the backend is running.", "warn");
      if (!state.data) $("loading").classList.add("hide");
    } finally {
      state.loading = false;
      $("refreshBtn").disabled = false;
    }
  }

  $("filters").addEventListener("submit", (event) => { event.preventDefault(); load(); });
  $("resetBtn").addEventListener("click", () => {
    for (const id of ["dateFrom", "dateTo", "workflow", "provider", "model"]) $(id).value = "";
    load();
  });
  $("saveToken").addEventListener("click", () => {
    const token = $("adminToken").value.trim();
    try {
      if (token) sessionStorage.setItem(TOKEN_KEY, token); else sessionStorage.removeItem(TOKEN_KEY);
    } catch (_) {}
    load();
  });

  try { $("adminToken").value = sessionStorage.getItem(TOKEN_KEY) || ""; } catch (_) {}
  load();
})();
