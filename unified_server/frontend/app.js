/* ==========================================================================
   Studio Task Manager — Main Dashboard Logic (Jobs, QC Checklist & QC Logs)
   AI QC Studio lives in its own dedicated window: qc-studio.html
   ========================================================================== */

const API = (() => {
    const BASE = (() => {
        if (window.location.port && window.location.port !== '5500' && window.location.port !== '3000')
            return window.location.origin;
        return 'http://127.0.0.1:4100';
    })();

    async function _fetch(path, opts = {}) {
        const url = BASE + path;
        const res = await fetch(url, {
            headers: { 'Content-Type': 'application/json', ...opts.headers },
            ...opts,
        });
        if (res.status === 204) return null;
        if (!res.ok) {
            const text = await res.text().catch(() => '');
            throw new Error(`HTTP ${res.status}: ${text}`);
        }
        return res.json();
    }

    return {
        BASE,
        health:    ()           => _fetch('/health'),
        workers:   ()           => _fetch('/workers'),
        taskTypes: ()           => _fetch('/task_types'),
        jobs:      (limit = 50) => _fetch(`/jobs?limit=${limit}`),
        job:       (id)         => _fetch(`/jobs/${id}`),
        submit:    (body)       => _fetch('/jobs', { method: 'POST', body: JSON.stringify(body) }),
        retry:     (id)         => _fetch(`/jobs/${id}/retry_failed`, { method: 'POST', body: '{}' }),
        cancel:    (id)         => _fetch(`/jobs/${id}/cancel`, { method: 'POST', body: '{}' }),
        delete:    (id)         => _fetch(`/jobs/${id}`, { method: 'DELETE' }),
        qcPlugins: ()           => _fetch('/qc/plugins'),
    };
})();

/* ==========================================================================
   STATE & HELPERS
   ========================================================================== */
let _taskTypes = [];
let _jobs = [];
let _qcPlugins = [];
let _selectedJobId = null;
let _lastQcLogText = '';
let _selectedQcNames = null; // null => all approved selected by default
let _defaultsApplied = false;

function _escape(s) {
    return String(s ?? '')
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;');
}

function fmtTime(iso) {
    if (!iso) return '';
    return iso.slice(0, 16).replace('T', ' ');
}

function openQcStudioWindow() {
    const win = window.open(
        'qc-studio.html',
        'studio_ai_qc_window',
        'width=1340,height=860,resizable=yes,scrollbars=yes'
    );
    if (win) {
        win.focus();
    } else {
        window.location.href = 'qc-studio.html';
    }
}

/* ==========================================================================
   A :: HEALTH & WORKER STATUS BAR
   ========================================================================== */
function renderStatusBar(health, workers, qcPlugins) {
    const online = health.status === 'ok';
    const dot = document.getElementById('status-dot');
    dot.className = 'dot ' + (online ? 'green' : 'red');

    document.getElementById('status-text').textContent = online ? 'Online' : 'Offline';
    document.getElementById('metric-workers').textContent =
        (workers || []).filter(w => w.alive).length;
    document.getElementById('metric-jobs').textContent = String(_jobs.length);
    const approvedCount = (qcPlugins || []).filter(
        p => p.stage === 'production' && !p.disabled && p.state === 'active'
    ).length;
    document.getElementById('metric-qc-rules').textContent = String(approvedCount);
    document.getElementById('metric-version').textContent = health.version || '?';
    document.getElementById('metric-mcp').textContent = health.mcp_enabled ? 'ON' : 'OFF';

    // Pre-fill User (USERNAME env) and Project (VSPROJECT env) once on first health response
    if (!_defaultsApplied && online) {
        _defaultsApplied = true;
        const userEl = document.getElementById('user');
        if (userEl && !userEl.value.trim() && health.default_user) {
            userEl.value = health.default_user;
        }
        const projEl = document.getElementById('project');
        if (projEl && !projEl.value.trim() && health.default_project) {
            projEl.value = health.default_project;
        }
    }
}

/* ==========================================================================
   B :: SCHEMA-DRIVEN JOB SUBMISSION FORM + APPROVED QC CHECKLIST
   ========================================================================== */
async function loadTaskTypes() {
    try {
        _taskTypes = await API.taskTypes() || [];
    } catch (_e) {
        _taskTypes = FALLBACK_TASK_TYPES;
    }
    renderTaskTypeSelect();
}

function renderTaskTypeSelect() {
    const sel = document.getElementById('task-type');
    sel.innerHTML = _taskTypes.map(t =>
        `<option value="${_escape(t.type)}">${_escape(t.label || t.type)}</option>`
    ).join('');
    sel.onchange = renderParamFields;
    renderParamFields();
}

function renderParamFields() {
    const type = document.getElementById('task-type').value;
    const spec = _taskTypes.find(t => t.type === type) || _taskTypes[0];
    if (!spec) return;

    document.getElementById('form-desc').textContent = spec.description || '';
    document.getElementById('app-name').value = spec.app_name || 'Maya';

    const container = document.getElementById('param-fields');
    container.innerHTML = (spec.fields || []).map(f => {
        const name = f.name;
        const label = f.label || name;
        const required = f.required ? '<span class="required">*</span>' : '';
        const def = f.default || '';
        if (f.kind === 'bool') {
            return `<div class="form-group">
                <label><input type="checkbox" id="field-${name}" ${def ? 'checked' : ''}> ${_escape(label)}${required}</label>
            </div>`;
        }
        return `<div class="form-group">
            <label for="field-${name}">${_escape(label)}${required}</label>
            <input type="text" id="field-${name}" value="${_escape(def)}" placeholder="${f.kind === 'file' ? '/path/to/scene.ma' : (f.kind === 'dir' ? '/path/to/output/' : _escape(label))}">
        </div>`;
    }).join('');

    renderQcChecklist();
}

function _approvedProductionQcPlugins() {
    return (_qcPlugins || []).filter(
        p => p.stage === 'production' && !p.disabled && p.state === 'active'
    );
}

function renderQcChecklist() {
    const box = document.getElementById('qc-checklist-box');
    const type = document.getElementById('task-type').value;
    if (type !== 'qc_validate') {
        box.classList.remove('visible');
        return;
    }
    box.classList.add('visible');

    const approved = _approvedProductionQcPlugins();
    const listEl = document.getElementById('qc-checklist-items');
    if (!approved.length) {
        document.getElementById('qc-checklist-summary').textContent = 'No approved QC items yet';
        listEl.innerHTML = `<p style="font-size:11px;color:var(--text-muted);">Open AI QC Studio to generate &amp; approve rules.</p>`;
        return;
    }

    const activeSet = _selectedQcNames === null
        ? new Set(approved.map(p => p.name))
        : _selectedQcNames;

    const checkedCount = approved.filter(p => activeSet.has(p.name)).length;
    document.getElementById('qc-checklist-summary').textContent =
        `QC Items (${checkedCount}/${approved.length} approved)`;

    const stagingWaiting = (_qcPlugins || []).filter(
        p => p.stage === 'staging' && !p.disabled
    );
    const stagingNote = stagingWaiting.length
        ? `<div style="margin-top:6px;padding-top:6px;border-top:1px solid var(--border);font-size:11px;color:var(--amber);">` +
          `${stagingWaiting.length} staging rule(s) waiting for Dry-Run &amp; Approve in ` +
          `<a href="/app/qc-studio.html" target="_blank" rel="noopener" style="color:var(--blue)">AI QC Studio &#8599;</a></div>`
        : '';

    listEl.innerHTML = approved.map(p => {
        const tgt = (p.rule && p.rule.target) || 'server';
        const checked = activeSet.has(p.name) ? 'checked' : '';
        return `<label class="qc-check-item">
            <input type="checkbox" class="qc-rule-cb" value="${_escape(p.name)}" ${checked} onchange="onQcCheckboxChange()" />
            <span class="qc-item-name">${_escape(p.name)}</span>
            <span class="badge ${tgt}">${tgt}</span>
        </label>`;
    }).join('') + stagingNote;
}

function onQcCheckboxChange() {
    const approved = _approvedProductionQcPlugins();
    const checked = new Set(
        Array.from(document.querySelectorAll('.qc-rule-cb:checked')).map(cb => cb.value)
    );
    _selectedQcNames = (checked.size === approved.length) ? null : checked;
    document.getElementById('qc-checklist-summary').textContent =
        `QC Items (${checked.size}/${approved.length} approved)`;
}

async function onSubmitJob() {
    const type = document.getElementById('task-type').value;
    const spec = _taskTypes.find(t => t.type === type);
    if (!spec) return;

    const payload = {};
    const missing = [];
    for (const f of (spec.fields || [])) {
        const el = document.getElementById('field-' + f.name);
        if (!el) continue;
        let val = el.type === 'checkbox' ? el.checked : el.value.trim();
        if (typeof val === 'string' && (f.kind === 'file' || f.kind === 'dir')) {
            val = val.replace(/^["']+|["']+$/g, '').trim();
        }
        if (f.required && !val) missing.push(f.label || f.name);
        if (val || val === true) payload[f.name] = val;
    }
    if (missing.length) {
        showFeedback(`Missing required fields: ${missing.join(', ')}`, 'error');
        return;
    }

    if (type === 'qc_validate' && _selectedQcNames !== null) {
        if (_selectedQcNames.size === 0) {
            showFeedback('Select at least one QC item to run.', 'error');
            return;
        }
        payload.rule_names = Array.from(_selectedQcNames);
    }

    const rawTarget = String(payload.scenefile || payload.asset_path || '')
        .replace(/^["']+|["']+$/g, '')
        .trim();
    const targetName = rawTarget.split(/[\\/]/).pop() || rawTarget || type;
    const prefix = type === 'playblast' ? 'Prism' : (spec.label || type).replace(/\s*\([^)]*\)\s*/g, '').trim();
    const title = document.getElementById('job-title').value.trim()
        || `${prefix}: ${targetName}`;
    const body = {
        kind: type,
        title: title,
        project: document.getElementById('project').value.trim() || 'default',
        user: document.getElementById('user').value.trim() || 'artist',
        config: {},
        tasks: [{
            type: type,
            app_name: document.getElementById('app-name').value.trim() || spec.app_name || 'Maya',
            payload: payload,
            max_attempts: parseInt(document.getElementById('max-attempts').value) || 2,
        }],
    };

    try {
        const result = await API.submit(body);
        showFeedback(`Job submitted: ${result.job_id}`, 'success');
        if (type === 'qc_validate') {
            _selectedJobId = result.job_id;
        }
        await refreshAll();
    } catch (e) {
        showFeedback(`Submit failed: ${e.message}`, 'error');
    }
}

function showFeedback(msg, type) {
    const el = document.getElementById('feedback');
    el.textContent = msg;
    el.className = 'feedback ' + type;
    setTimeout(() => { el.className = 'feedback'; }, 6000);
}

/* ==========================================================================
   D :: JOB BOARD
   ========================================================================== */
function _jobQcSummaryBadge(job) {
    let passed = 0, failed = 0, total = 0;
    for (const t of (job.tasks || [])) {
        const rep = t.result && t.result.qc_report;
        if (rep && typeof rep.total_count === 'number') {
            passed += rep.passed_count || 0;
            failed += rep.failed_count || 0;
            total += rep.total_count || 0;
        }
    }
    if (!total) return '';
    if (failed === 0) {
        return ` <span class="badge pass" title="All QC checks passed">${passed}/${total} QC</span>`;
    }
    return ` <span class="badge fail" title="${failed} QC item(s) failed">${passed}/${total} QC</span>`;
}

function renderJobBoard(jobs) {
    _jobs = jobs || [];
    document.getElementById('job-count').textContent = _jobs.length;
    const tbody = document.getElementById('job-tbody');

    if (!_jobs.length) {
        tbody.innerHTML = `<tr><td colspan="6" class="empty-state"><p>No jobs yet. Submit one from the form.</p></td></tr>`;
        return;
    }

    tbody.innerHTML = _jobs.map(j => {
        const tasks = j.tasks || [];
        const done = tasks.filter(t => t.status === 'done').length;
        const sel = j.id === _selectedJobId ? ' selected' : '';
        const qcBadge = _jobQcSummaryBadge(j);
        return `<tr class="${sel}" data-job-id="${_escape(j.id)}" onclick="selectJob('${_escape(j.id)}')">
            <td class="col-title" title="${_escape(j.title || '')}">${_escape(j.title || j.id)}</td>
            <td class="col-kind">${_escape(j.kind || '')}</td>
            <td class="col-status"><span class="badge ${j.status || 'pending'}">${_escape(j.status || 'pending')}</span></td>
            <td class="col-created">${fmtTime(j.created)}</td>
            <td class="col-progress">${done}/${tasks.length}${qcBadge}</td>
            <td class="col-actions">
                <div class="actions-inline" onclick="event.stopPropagation()">
                    <button onclick="retryJob('${_escape(j.id)}')" title="Retry failed tasks">Retry</button>
                    <button onclick="cancelJob('${_escape(j.id)}')" title="Cancel pending tasks">Cancel</button>
                    <button class="danger" onclick="deleteJob('${_escape(j.id)}')" title="Delete permanently">Delete</button>
                </div>
            </td>
        </tr>`;
    }).join('');
}

function selectJob(jobId) {
    _selectedJobId = (jobId === _selectedJobId) ? null : jobId;
    renderJobBoard(_jobs);
    renderDetailPanel();
}

async function retryJob(id) {
    try { await API.retry(id); refreshAll(); }
    catch (e) { alert('Retry failed: ' + e.message); }
}
async function cancelJob(id) {
    if (!confirm('Cancel pending tasks in this job?')) return;
    try { await API.cancel(id); refreshAll(); }
    catch (e) { alert('Cancel failed: ' + e.message); }
}
async function deleteJob(id) {
    if (!confirm('Delete this job permanently?')) return;
    try { await API.delete(id); _selectedJobId = null; refreshAll(); }
    catch (e) { alert('Delete failed: ' + e.message); }
}

/* ==========================================================================
   E :: TASK DETAIL PANEL + PER-ITEM PASS/FAIL QC LOG VIEWER
   ========================================================================== */
function renderDetailPanel() {
    const panel = document.getElementById('detail-panel');
    const job = _jobs.find(j => j.id === _selectedJobId);

    if (!job) {
        panel.classList.remove('active');
        return;
    }

    panel.classList.add('active');
    document.getElementById('detail-title').textContent = job.title || job.id;
    document.getElementById('detail-id').textContent = job.id;

    const tasks = job.tasks || [];
    document.getElementById('task-tbody').innerHTML = tasks.map(t => {
        const p = t.payload || {};
        const r = t.result || {};
        const target = [p.seq, p.shot].filter(Boolean).join('-')
            || String(p.scenefile || p.asset_path || '').split(/[\\/]/).pop()
            || t.id;
        const output = r.output || t.error || '';
        const isErr = t.status === 'failed';
        const outClass = isErr ? 'err-text' : 'col-output';
        const outDisplay = isErr
            ? (t.error || 'Unknown error')
            : (r.skipped
                ? `(skipped — already exists)${output ? ' ' + output : ''}`
                : (output || '—'));
        return `<tr>
            <td>${_escape(target)}</td>
            <td>${_escape(t.type || '')}</td>
            <td><span class="badge ${t.status || 'pending'}">${_escape(t.status || 'pending')}</span></td>
            <td>${t.attempts || 0}/${t.max_attempts || '—'}</td>
            <td class="${outClass}" title="${_escape(String(outDisplay))}">${_escape(String(outDisplay))}</td>
        </tr>`;
    }).join('');

    renderJobQcLogs(job);
}

function renderJobQcLogs(job) {
    const sec = document.getElementById('qc-log-section');
    const items = [];
    const logLines = [];

    for (const t of (job.tasks || [])) {
        const rep = t.result && t.result.qc_report;
        if (rep && Array.isArray(rep.results)) {
            items.push(...rep.results);
            if (Array.isArray(rep.log_lines)) logLines.push(...rep.log_lines);
        }
    }

    if (!items.length && job.config && job.config._server_qc_results) {
        for (const arr of Object.values(job.config._server_qc_results)) {
            if (Array.isArray(arr)) items.push(...arr);
        }
    }

    if (!items.length) {
        sec.classList.remove('active');
        _lastQcLogText = '';
        return;
    }

    sec.classList.add('active');
    const passed = items.filter(i => i.passed).length;
    const failed = items.length - passed;
    const allOk = failed === 0;

    const badge = document.getElementById('qc-overall-badge');
    badge.textContent = allOk ? 'ALL PASSED' : `${failed} FAILED`;
    badge.className = 'badge ' + (allOk ? 'pass' : 'fail');

    document.getElementById('qc-counts').innerHTML =
        `<span class="pass-num">${passed} passed</span> · <span class="fail-num">${failed} failed</span> · ${items.length} total`;

    document.getElementById('qc-items-tbody').innerHTML = items.map(item => {
        const verdict = item.passed ? 'PASS' : 'FAIL';
        const vClass = item.passed ? 'pass' : 'fail';
        const tgt = item.target || 'server';
        const issues = item.issues || [];
        let detailsHtml = `<span style="color:var(--green)">No issues found</span>`;
        if (issues.length) {
            detailsHtml = `<ul class="qc-issue-list">` + issues.map(iss => {
                const sev = String(iss.severity || 'error').toLowerCase();
                const loc = iss.target ? ` <code style="color:var(--text-muted)">@ ${_escape(iss.target)}</code>` : '';
                return `<li><span class="sev-${sev}">[${_escape(sev.toUpperCase())} ${_escape(iss.code || 'QC')}]</span> ${_escape(iss.message || '')}${loc}</li>`;
            }).join('') + `</ul>`;
        }
        return `<tr>
            <td style="font-family:var(--font-mono);font-size:12px;">${_escape(item.rule)}</td>
            <td><span class="badge ${tgt}">${_escape(tgt)}</span></td>
            <td><span class="badge ${vClass}">${verdict}</span></td>
            <td>${item.duration_ms != null ? item.duration_ms + ' ms' : '—'}</td>
            <td>${detailsHtml}</td>
        </tr>`;
    }).join('');

    const fallbackLines = items.map(i =>
        `[${i.passed ? 'PASS' : 'FAIL'}] ${i.rule} (${i.target || 'server'}) - ${(i.issues || []).length} issue(s)`
    );
    _lastQcLogText = (logLines.length ? logLines : fallbackLines).join('\n');
    document.getElementById('qc-raw-log').textContent = _lastQcLogText;
}

function closeDetail() {
    _selectedJobId = null;
    renderJobBoard(_jobs);
    renderDetailPanel();
}

/* ==========================================================================
   MAIN LOOP
   ========================================================================== */
async function refreshAll() {
    try {
        const [health, workers, jobs, qcPlugins] = await Promise.all([
            API.health(),
            API.workers(),
            API.jobs(50),
            API.qcPlugins().catch(() => []),
        ]);
        _qcPlugins = qcPlugins || [];
        renderJobBoard(jobs);
        renderQcChecklist();
        renderStatusBar(health, workers, _qcPlugins);
        renderDetailPanel();
    } catch (e) {
        document.getElementById('status-dot').className = 'dot red';
        document.getElementById('status-text').textContent = 'Offline';
        console.warn('Poll failed:', e.message);
    }
}

document.addEventListener('DOMContentLoaded', () => {
    loadTaskTypes();
    refreshAll();
    setInterval(refreshAll, 3000);

    document.getElementById('submit-btn').addEventListener('click', onSubmitJob);
    document.getElementById('close-detail').addEventListener('click', closeDetail);

    document.getElementById('copy-qc-log-btn').addEventListener('click', async () => {
        if (!_lastQcLogText) return;
        try {
            await navigator.clipboard.writeText(_lastQcLogText);
            const btn = document.getElementById('copy-qc-log-btn');
            btn.textContent = 'Copied!';
            setTimeout(() => { btn.textContent = 'Copy QC Log'; }, 1800);
        } catch (_e) {}
    });

    document.getElementById('qc-select-all').addEventListener('click', () => {
        _selectedQcNames = null;
        renderQcChecklist();
    });
    document.getElementById('qc-select-none').addEventListener('click', () => {
        _selectedQcNames = new Set();
        renderQcChecklist();
    });

    document.getElementById('advanced-toggle').addEventListener('click', function () {
        const sec = document.getElementById('advanced-section');
        const show = sec.style.display === 'block';
        sec.style.display = show ? 'none' : 'block';
        this.textContent = show ? '▸ Advanced options' : '▾ Advanced options';
    });
});

const FALLBACK_TASK_TYPES = [
    {
        type: 'playblast', label: 'Playblast (Maya / Prism)', app_name: 'Maya',
        description: 'Open scene in Maya and run Prism Playblast state.',
        fields: [
            { name: 'scenefile', label: 'Scene File', kind: 'file', required: true, default: '' },
            { name: 'seq', label: 'Sequence', kind: 'text', required: false, default: '' },
            { name: 'shot', label: 'Shot', kind: 'text', required: false, default: '' },
            { name: 'expected_output_dir', label: 'Output Dir (optional)', kind: 'dir', required: false, default: '' },
        ],
    },
    {
        type: 'qc_validate', label: 'QC Validate Scene (Maya)', app_name: 'Maya',
        description: 'Run studio QC validators on a scene file.',
        fields: [
            { name: 'scenefile', label: 'Scene File', kind: 'file', required: true, default: '' },
            { name: 'seq', label: 'Sequence', kind: 'text', required: false, default: '' },
            { name: 'shot', label: 'Shot', kind: 'text', required: false, default: '' },
            { name: 'auto_fix', label: 'Auto-Fix Issues', kind: 'bool', required: false, default: false },
        ],
    },
];
