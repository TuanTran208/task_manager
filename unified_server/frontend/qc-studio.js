/* ==========================================================================
   AI QC Studio — Dedicated Window Logic
   Zero-setup OpenAI-compatible proxy (default: http://127.0.0.1:38471/litellm/v1)
   with automatic model discovery, SSO 401 handling, and iterative QC refinement.
   ========================================================================== */

const DEFAULT_GATEWAY_URL = 'http://127.0.0.1:38471/litellm/v1';
const DEFAULT_SSO_LOGIN_URL = 'http://127.0.0.1:38471/__vts/login';

function _resolveSsoUrl(baseUrl, explicitUrl) {
    if (explicitUrl) return explicitUrl;
    try {
        const u = new URL(baseUrl || DEFAULT_GATEWAY_URL);
        if (u.hostname === '127.0.0.1' || u.hostname === 'localhost') {
            return `${u.origin}/__vts/login`;
        }
    } catch (_e) {}
    return DEFAULT_SSO_LOGIN_URL;
}

const API = (() => {
    const BASE = (() => {
        if (window.location.port && window.location.port !== '5500' && window.location.port !== '3000')
            return window.location.origin;
        return 'http://127.0.0.1:4100';
    })();

    async function _fetch(path, opts = {}) {
        const res = await fetch(BASE + path, {
            headers: { 'Content-Type': 'application/json', ...opts.headers },
            ...opts,
        });
        if (res.status === 204) return null;
        if (!res.ok) {
            let body = null;
            try { body = await res.json(); } catch (_e) {}
            const err = new Error(
                (body && body.detail && (body.detail.message || body.detail)) || `HTTP ${res.status}`
            );
            err.status = res.status;
            err.detail = body ? body.detail : null;
            throw err;
        }
        return res.json();
    }

    return {
        qcPlugins:   ()                 => _fetch('/qc/plugins'),
        qcPlugin:    (name)             => _fetch(`/qc/plugins/${encodeURIComponent(name)}`),
        qcAiModels:  (baseUrl)          => _fetch('/qc/ai/models' + (baseUrl ? `?base_url=${encodeURIComponent(baseUrl)}` : '')),
        qcAiChat:    (body)             => _fetch('/qc/ai/chat', { method: 'POST', body: JSON.stringify(body) }),
        qcDryRun:    (name, sample)     => _fetch(`/qc/plugins/${encodeURIComponent(name)}/dry_run`, {
            method: 'POST', body: JSON.stringify({ sample_input: sample || {} }),
        }),
        qcApprove:   (name, approvedBy) => _fetch(`/qc/plugins/${encodeURIComponent(name)}/approve`, {
            method: 'POST', body: JSON.stringify({ approved_by: approvedBy || 'ta' }),
        }),
        qcDisable:   (name)             => _fetch(`/qc/plugins/${encodeURIComponent(name)}/disable`, {
            method: 'POST', body: '{}',
        }),
        qcDelete:    (name)             => _fetch(`/qc/plugins/${encodeURIComponent(name)}`, {
            method: 'DELETE',
        }),
        qcTestScene: (name, scenefile)  => _fetch(`/qc/plugins/${encodeURIComponent(name)}/test_scene`, {
            method: 'POST',
            body: JSON.stringify({ scenefile: scenefile, project: 'default', user: 'artist' }),
        }),
    };
})();

let _qcPlugins = [];
let _libFilter = 'all';
let _chatHistory = [];
let _lastPrompt = '';
let _editingRule = null;           // active QC rule name being refined in chat
let _lastTestJobByRule = {};       // rule_name -> latest Maya test job_id

function _escape(s) {
    return String(s ?? '')
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;');
}

/* ==========================================================================
   ACTIVE RULE EDITING MODE (Iterative Refinement)
   ========================================================================== */
function setEditingRule(name, { announce = false } = {}) {
    _editingRule = name || null;
    const bar = document.getElementById('editing-rule-bar');
    const label = document.getElementById('editing-rule-name');
    const sendBtn = document.getElementById('chat-send-btn');
    const input = document.getElementById('chat-input');

    if (_editingRule) {
        label.textContent = _editingRule;
        bar.classList.add('visible');
        sendBtn.textContent = 'Update QC';
        input.placeholder = `Tell AI how to fix or improve "${_editingRule}" (e.g. "check panZoomEnabled on camera shape, not translateX")...`;
        if (announce) {
            API.qcPlugin(_editingRule).then(info => {
                const el = document.createElement('div');
                el.className = 'chat-msg assistant';
                el.innerHTML = `
                    <div class="msg-meta">
                        <strong>Loaded for refinement: <code style="font-family:var(--font-mono)">${_escape(_editingRule)}</code></strong>
                        <span class="badge ${info.stage || 'staging'}">${_escape(info.stage || 'staging')}</span>
                    </div>
                    <p>Tell me what failed or what you want to change — I will update <code>plugins/qc/${_escape(_editingRule)}.py</code> in place with full context of its current code and latest test results.</p>
                    ${info.source_code ? `<details><summary>Inspect current code</summary><pre class="code-preview">${_escape(info.source_code)}</pre></details>` : ''}
                `;
                appendChatEl(el);
            }).catch(() => {});
        }
    } else {
        bar.classList.remove('visible');
        sendBtn.textContent = 'Generate QC';
        input.placeholder = 'Describe a new QC check (Enter to send, Shift+Enter for newline)...';
    }
    renderLibrary();
}

function clearEditingRule() {
    _chatHistory = [];
    setEditingRule(null);
}

/* ==========================================================================
   GATEWAY SETTINGS & ZERO-SETUP MODEL DISCOVERY
   ========================================================================== */
function loadSettings() {
    const savedUrl = localStorage.getItem('qc_ai_base_url') || DEFAULT_GATEWAY_URL;
    document.getElementById('ai-base-url').value = savedUrl;
    document.getElementById('ai-api-key').value = localStorage.getItem('qc_ai_api_key') || '';
    document.getElementById('ai-force-offline').checked = localStorage.getItem('qc_ai_force_offline') === '1';
}

function saveSettings() {
    const url = document.getElementById('ai-base-url').value.trim() || DEFAULT_GATEWAY_URL;
    localStorage.setItem('qc_ai_base_url', url);
    localStorage.setItem('qc_ai_api_key', document.getElementById('ai-api-key').value.trim());
    localStorage.setItem('qc_ai_force_offline', document.getElementById('ai-force-offline').checked ? '1' : '0');
    const saved = document.getElementById('ai-settings-saved');
    saved.textContent = 'Applied';
    setTimeout(() => { saved.textContent = ''; }, 2000);
    discoverModels();
}

function showSsoBanner(message, authUrl) {
    const banner = document.getElementById('sso-banner');
    const baseUrl = document.getElementById('ai-base-url').value.trim() || DEFAULT_GATEWAY_URL;
    const targetUrl = _resolveSsoUrl(baseUrl, authUrl);
    document.getElementById('sso-message').textContent =
        message || 'SSO sign-in is required by the local AI gateway.';
    const link = document.getElementById('sso-link');
    link.href = targetUrl;
    link.style.display = 'inline-flex';
    const headerBtn = document.getElementById('header-sso-btn');
    if (headerBtn) headerBtn.href = targetUrl;
    banner.classList.add('visible');
}

function hideSsoBanner() {
    document.getElementById('sso-banner').classList.remove('visible');
}

async function discoverModels() {
    const sel = document.getElementById('ai-model-select');
    const dot = document.getElementById('ai-conn-dot');
    const badge = document.getElementById('ai-mode-badge');
    const forceOff = document.getElementById('ai-force-offline').checked;
    const baseUrl = document.getElementById('ai-base-url').value.trim() || DEFAULT_GATEWAY_URL;
    const headerBtn = document.getElementById('header-sso-btn');
    if (headerBtn) headerBtn.href = _resolveSsoUrl(baseUrl, null);

    if (forceOff) {
        hideSsoBanner();
        dot.className = 'dot amber';
        badge.textContent = 'Offline Template';
        badge.className = 'badge staging';
        sel.innerHTML = `<option value="">Offline Template Generator</option>`;
        sel.disabled = true;
        return;
    }

    sel.disabled = false;
    const savedModel = localStorage.getItem('qc_ai_model') || '';

    try {
        const res = await API.qcAiModels(baseUrl);
        if (res.sso_required) {
            dot.className = 'dot amber';
            badge.textContent = 'SSO Sign-In Needed';
            badge.className = 'badge staging';
            showSsoBanner(res.error, res.auth_url);
            sel.innerHTML = `<option value="${_escape(savedModel)}">${_escape(savedModel || 'Sign in via SSO to load models')}</option>`;
            return;
        }
        if (res.ok && res.models && res.models.length) {
            hideSsoBanner();
            dot.className = 'dot green';
            badge.textContent = 'LiteLLM Ready';
            badge.className = 'badge active';
            const chosen = (savedModel && res.models.includes(savedModel))
                ? savedModel
                : (res.default_model || res.models[0]);
            sel.innerHTML = res.models.map(m =>
                `<option value="${_escape(m)}" ${m === chosen ? 'selected' : ''}>${_escape(m)}</option>`
            ).join('');
            localStorage.setItem('qc_ai_model', chosen);
            return;
        }
        // Gateway momentarily returned error: preserve saved model and DO NOT silently enable offline fallback
        dot.className = 'dot red';
        badge.textContent = 'Gateway Error (Click ↻)';
        badge.className = 'badge fail';
        if (savedModel) {
            sel.innerHTML = `<option value="${_escape(savedModel)}">${_escape(savedModel)} (saved)</option>`;
        } else {
            sel.innerHTML = `<option value="">Gateway unavailable — click ↻</option>`;
        }
    } catch (_e) {
        dot.className = 'dot red';
        badge.textContent = 'Server Unreachable';
        badge.className = 'badge fail';
    }
}

/* ==========================================================================
   AI QC CHAT (Create & Iteratively Improve)
   ========================================================================== */
function usePromptChip(text) {
    const input = document.getElementById('chat-input');
    input.value = text;
    input.focus();
}

function appendChatEl(el) {
    const box = document.getElementById('chat-messages');
    box.appendChild(el);
    box.scrollTop = box.scrollHeight;
}

async function sendQcChat(overrideMsg) {
    const input = document.getElementById('chat-input');
    const msg = (overrideMsg !== undefined ? overrideMsg : input.value).trim();
    if (!msg) return;

    _lastPrompt = msg;
    const btn = document.getElementById('chat-send-btn');
    btn.disabled = true;
    if (overrideMsg === undefined) input.value = '';

    const userEl = document.createElement('div');
    userEl.className = 'chat-msg user';
    userEl.textContent = _editingRule ? `[Improving ${_editingRule}] ${msg}` : msg;
    appendChatEl(userEl);

    const loadingEl = document.createElement('div');
    loadingEl.className = 'chat-msg assistant';
    loadingEl.innerHTML = `<span style="color:var(--text-muted)">${
        _editingRule
            ? `Refining <code>${_escape(_editingRule)}</code> with AI &amp; hot-reloading in qc_staging...`
            : 'Calling AI gateway to generate AST-verified QC plugin...'
    }</span>`;
    appendChatEl(loadingEl);

    // IMPORTANT: Never silently fall back to offline templates unless the user explicitly checked the box!
    const forceOff = document.getElementById('ai-force-offline').checked;
    const selectedModel = document.getElementById('ai-model-select').value.trim() || localStorage.getItem('qc_ai_model') || null;
    const reqBody = {
        message: msg,
        target: document.getElementById('chat-target').value,
        history: _chatHistory.slice(-8),
        auto_propose: true,
        base_url: document.getElementById('ai-base-url').value.trim() || DEFAULT_GATEWAY_URL,
        api_key: document.getElementById('ai-api-key').value.trim() || null,
        model: selectedModel,
        force_offline: forceOff,
        editing_rule: _editingRule,
        test_job_id: _editingRule ? (_lastTestJobByRule[_editingRule] || null) : null,
    };

    try {
        const resp = await API.qcAiChat(reqBody);
        hideSsoBanner();
        const gen = resp.generated;
        const prop = resp.proposal || {};
        const dr = resp.dry_run || null;
        const drPassed = !!(dr && dr.passed);

        // Pin this rule as the active rule so the user can immediately chat to refine it!
        setEditingRule(gen.name, { announce: false });

        _chatHistory.push({ role: 'user', content: msg });
        _chatHistory.push({
            role: 'assistant',
            content: `${gen.edited ? 'Updated' : 'Generated'} QC rule ${gen.name}: ${gen.explanation || gen.description}`,
        });

        const cardId = 'qc-card-' + Date.now();
        const sampleJson = JSON.stringify(gen.sample_input || {}, null, 0);
        const stageState = (prop.plugin && prop.plugin.state) || (prop.ok ? 'active' : 'failed');
        const drBadge = dr
            ? `<span class="badge ${drPassed ? 'pass' : 'fail'}">Dry-Run: ${drPassed ? 'PASS' : 'FAIL'}</span>`
            : '';
        const actionTag = gen.edited ? `<span class="badge server">UPDATED</span>` : `<span class="badge active">NEW</span>`;

        loadingEl.innerHTML = `
            <div class="msg-meta">
                ${actionTag}
                <strong style="font-family:var(--font-mono)">${_escape(gen.name)}</strong>
                <span class="badge ${gen.target}">${_escape(gen.target)}</span>
                <span class="badge staging">staging: ${_escape(stageState)}</span>
                ${drBadge}
                <span style="font-size:11px;color:var(--text-muted);margin-left:auto;">${_escape(gen.model || gen.mode || '')}</span>
            </div>
            <p>${_escape(gen.explanation || gen.description || '')}</p>
            ${prop.plugin && prop.plugin.last_error ? `<p style="color:var(--red);font-size:12px;margin-top:6px;">Error: ${_escape(prop.plugin.last_error)}</p>` : ''}
            ${dr && !drPassed && dr.result && dr.result.issues && dr.result.issues.length
                ? `<p style="color:var(--amber);font-size:12px;margin-top:6px;">Dry-run issue: ${_escape(dr.result.issues[0].message || '')}</p>`
                : ''}
            <details open>
                <summary>Plugin code (plugins/qc/${_escape(gen.name)}.py)</summary>
                <pre class="code-preview">${_escape(gen.source_code)}</pre>
            </details>
            <input type="text" id="${cardId}-sample" class="chat-sample-input" value="${_escape(sampleJson)}" title="Sample input JSON for Dry-Run" />
            <div class="chat-card-actions">
                <button type="button" class="btn btn-secondary btn-sm" onclick="runCardDryRun('${_escape(gen.name)}', '${cardId}')">Dry-Run</button>
                <button type="button" class="btn btn-secondary btn-sm" onclick="testRuleOnScene('${_escape(gen.name)}', '${cardId}')">Test on Scene</button>
                <button type="button" id="${cardId}-approve" class="btn btn-primary btn-sm" ${drPassed ? '' : 'disabled'} onclick="approveRule('${_escape(gen.name)}', '${cardId}')">Approve to Production</button>
                <span id="${cardId}-status" style="font-size:12px;color:var(--text-secondary);"></span>
            </div>
        `;
        await refreshLibrary();
    } catch (e) {
        if (e.status === 401 && e.detail && e.detail.sso_required) {
            showSsoBanner(e.detail.message, e.detail.auth_url);
            loadingEl.innerHTML = `<span style="color:var(--amber)">SSO sign-in required — authenticate in the banner above and click Retry.</span>`;
        } else {
            loadingEl.innerHTML = `
                <div style="color:var(--red);margin-bottom:6px;">AI generation failed: ${_escape(e.message)}</div>
                <button type="button" class="btn btn-secondary btn-sm" onclick="retryLastPrompt()">Retry with AI</button>
            `;
        }
    } finally {
        btn.disabled = false;
    }
}

async function retryLastPrompt() {
    await discoverModels();
    if (_lastPrompt) await sendQcChat(_lastPrompt);
}

async function runCardDryRun(name, cardId) {
    const statusEl = document.getElementById(cardId + '-status');
    const approveBtn = document.getElementById(cardId + '-approve');
    let sample = {};
    try {
        const raw = document.getElementById(cardId + '-sample').value.trim();
        sample = raw ? JSON.parse(raw) : {};
    } catch (_e) {
        statusEl.textContent = 'Invalid JSON in sample input';
        statusEl.style.color = 'var(--red)';
        return;
    }
    statusEl.textContent = 'Running dry-run...';
    statusEl.style.color = 'var(--text-secondary)';
    try {
        const res = await API.qcDryRun(name, sample);
        if (res.passed) {
            statusEl.textContent = 'Dry-run PASSED — ready to approve';
            statusEl.style.color = 'var(--green)';
            approveBtn.disabled = false;
        } else {
            const iss = (res.result && res.result.issues && res.result.issues[0] && res.result.issues[0].message) || 'Check failed on sample';
            statusEl.textContent = `Dry-run FAIL: ${iss}`;
            statusEl.style.color = 'var(--amber)';
        }
        await refreshLibrary();
    } catch (e) {
        statusEl.textContent = 'Error: ' + e.message;
        statusEl.style.color = 'var(--red)';
    }
}

async function approveRule(name, cardId) {
    const statusEl = cardId ? document.getElementById(cardId + '-status') : null;
    try {
        await API.qcApprove(name, 'ta');
        if (statusEl) {
            statusEl.textContent = 'Approved & live in production!';
            statusEl.style.color = 'var(--green)';
            const btn = document.getElementById(cardId + '-approve');
            if (btn) btn.disabled = true;
        }
        await refreshLibrary();
    } catch (e) {
        if (statusEl) {
            statusEl.textContent = 'Approve failed: ' + e.message;
            statusEl.style.color = 'var(--red)';
        } else {
            alert('Approve failed: ' + e.message);
        }
    }
}

async function quickDryRun(name) {
    const sample = { scenefile: 'D:/projects/ARK/shots/sq010_sh020_anim_v0001.ma', seq: 'sq010', shot: 'sh020' };
    try {
        const res = await API.qcDryRun(name, sample);
        alert(`Dry-run ${name}: ${res.passed ? 'PASSED' : 'FAILED'}`);
        await refreshLibrary();
    } catch (e) {
        alert('Dry-run failed: ' + e.message);
    }
}

async function disableRule(name) {
    if (!confirm(`Disable QC rule "${name}"?`)) return;
    try {
        await API.qcDisable(name);
        await refreshLibrary();
    } catch (e) {
        alert('Disable failed: ' + e.message);
    }
}

async function deleteRule(name) {
    if (!confirm(`Permanently delete QC rule "${name}" and its .py file?`)) return;
    try {
        await API.qcDelete(name);
        if (_editingRule === name) clearEditingRule();
        await refreshLibrary();
    } catch (e) {
        alert('Delete failed: ' + e.message);
    }
}

async function testRuleOnScene(name, cardId) {
    const lastPath = localStorage.getItem('qc_last_test_scene') || '';
    const scenefile = prompt(`Enter scene file path (.ma) to test QC rule "${name}":`, lastPath);
    if (!scenefile || !scenefile.trim()) return;
    const clean = scenefile.trim().replace(/^["']+|["']+$/g, '');
    localStorage.setItem('qc_last_test_scene', clean);

    const statusEl = cardId ? document.getElementById(cardId + '-status') : null;
    if (statusEl) {
        statusEl.textContent = 'Running test on scene...';
        statusEl.style.color = 'var(--text-secondary)';
    }
    try {
        const res = await API.qcTestScene(name, clean);
        if (res.target === 'server' && res.report) {
            const ok = res.report.passed;
            const nIssues = (res.report.issues || []).length;
            const msg = `Server test ${ok ? 'PASSED' : 'FAILED'} (${nIssues} issue(s))`;
            if (statusEl) {
                statusEl.textContent = msg;
                statusEl.style.color = ok ? 'var(--green)' : 'var(--red)';
            } else {
                const detail = (res.report.issues || []).map(i => `- [${i.code}] ${i.message}`).join('\n');
                alert(`${msg}${detail ? '\n\n' + detail : ''}`);
            }
        } else if (res.job_id) {
            _lastTestJobByRule[name] = res.job_id;
            const msg = `Dispatched Maya QC test job: ${res.job_id} — once Maya finishes, type feedback in chat to improve "${name}"!`;
            if (statusEl) {
                statusEl.innerHTML = `Maya test job <a href="/app/" target="_blank" style="color:var(--blue)">${_escape(res.job_id)}</a> dispatched (results auto-fed to AI on next reply)`;
            } else {
                alert(msg);
            }
        }
    } catch (e) {
        if (statusEl) {
            statusEl.textContent = 'Test failed: ' + e.message;
            statusEl.style.color = 'var(--red)';
        } else {
            alert('Test failed: ' + e.message);
        }
    }
}

/* ==========================================================================
   LIVE QC RULES LIBRARY (Right Sidebar)
   ========================================================================== */
function setLibFilter(filter) {
    _libFilter = filter;
    document.querySelectorAll('.pill-btn').forEach(btn => {
        btn.classList.toggle('active', btn.dataset.filter === filter);
    });
    renderLibrary();
}

function renderLibrary() {
    const list = document.getElementById('qc-library-list');
    const filtered = _qcPlugins.filter(p => {
        if (_libFilter === 'production') return p.stage === 'production' && !p.disabled;
        if (_libFilter === 'staging') return p.stage === 'staging' && !p.disabled;
        return true;
    });
    document.getElementById('qc-lib-count').textContent = String(_qcPlugins.length);

    if (!filtered.length) {
        list.innerHTML = `<div class="empty-state"><p>No QC rules in this view.</p></div>`;
        return;
    }

    list.innerHTML = filtered.map(p => {
        const tgt = (p.rule && p.rule.target) || 'server';
        const stage = p.disabled ? 'disabled' : (p.stage || 'staging');
        const canApprove = !p.disabled && p.stage === 'staging' && p.dry_run_passed;
        const isEditing = _editingRule === p.name;
        const canDelete = p.name !== 'playblast_output_qc';
        return `<div class="lib-rule-card" style="${isEditing ? 'border-color:var(--border-focus);background:rgba(83,155,245,0.08);' : ''}">
            <div class="lib-rule-top">
                <strong style="font-family:var(--font-mono);font-size:12px;">${_escape(p.name)}</strong>
                <span class="badge ${tgt}">${_escape(tgt)}</span>
                <span class="badge ${stage}">${_escape(stage)}</span>
                ${p.dry_run_passed ? `<span class="badge pass">DR OK</span>` : ''}
                ${isEditing ? `<span class="badge server">EDITING</span>` : ''}
            </div>
            <p class="lib-rule-desc">${_escape((p.rule && p.rule.description) || p.last_error || '')}</p>
            <div class="lib-rule-actions">
                <button type="button" class="btn btn-secondary btn-sm" onclick="setEditingRule('${_escape(p.name)}', {announce:true})">Improve in Chat</button>
                <button type="button" class="btn btn-secondary btn-sm" onclick="quickDryRun('${_escape(p.name)}')">Dry-Run</button>
                <button type="button" class="btn btn-secondary btn-sm" onclick="testRuleOnScene('${_escape(p.name)}', null)">Test Scene</button>
                ${canApprove ? `<button type="button" class="btn btn-primary btn-sm" onclick="approveRule('${_escape(p.name)}', null)">Approve</button>` : ''}
                ${!p.disabled ? `<button type="button" class="btn btn-secondary btn-sm" onclick="disableRule('${_escape(p.name)}')">Disable</button>` : ''}
                ${canDelete ? `<button type="button" class="btn btn-danger btn-sm" onclick="deleteRule('${_escape(p.name)}')">Delete</button>` : ''}
            </div>
        </div>`;
    }).join('');
}

async function refreshLibrary() {
    try {
        _qcPlugins = await API.qcPlugins() || [];
        renderLibrary();
    } catch (_e) {}
}

document.addEventListener('DOMContentLoaded', () => {
    loadSettings();
    discoverModels();
    refreshLibrary();
    setInterval(refreshLibrary, 4000);

    document.getElementById('ai-model-select').addEventListener('change', e => {
        if (e.target.value) localStorage.setItem('qc_ai_model', e.target.value);
    });
    document.getElementById('refresh-models-btn').addEventListener('click', discoverModels);
    document.getElementById('ai-settings-toggle').addEventListener('click', () => {
        document.getElementById('ai-settings-panel').classList.toggle('open');
    });
    document.getElementById('ai-settings-save').addEventListener('click', saveSettings);
    document.getElementById('chat-send-btn').addEventListener('click', () => sendQcChat());
    document.getElementById('chat-input').addEventListener('keydown', e => {
        if (e.key === 'Enter' && !e.shiftKey) {
            e.preventDefault();
            sendQcChat();
        }
    });
    document.getElementById('sso-retry-btn').addEventListener('click', retryLastPrompt);
});
