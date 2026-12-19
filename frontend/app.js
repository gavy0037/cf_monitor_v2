let document_handle = "";
let _sessionEpoch = 0; // bumped on login/logout to discard stale responses even for the same handle
let _revisitSeq = 0;   // bumped on revisit list/summary fetches and resets so stale reads never overwrite newer ones
const API_BASE_URL = ""; // Relative URL since we mount the frontend on FastAPI

const TZ = -new Date().getTimezoneOffset(); // minutes east of UTC; "today" follows the browser
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const enc = encodeURIComponent;
function toast(msg, kind = "ok") {
    const t = document.createElement("div");
    t.className = `toast ${kind}`;
    t.textContent = msg;
    document.getElementById("toasts").appendChild(t);
    setTimeout(() => t.remove(), 3500);
}
const skeleton = (n = 4) => Array.from({length: n}, () => '<div class="skeleton"></div>').join("");
const timeAgo = (ts) => {
    const m = Math.floor((Date.now() / 1000 - ts) / 60);
    return m < 1 ? "just now" : m < 60 ? `${m}m ago` : m < 1440 ? `${Math.floor(m / 60)}h ago` : `${Math.floor(m / 1440)}d ago`;
};
const localDay = (ts) => new Date((ts + TZ * 60) * 1000).toISOString().slice(0, 10);
const cfLink = (p) => `https://codeforces.com/problemset/problem/${p.contestId}/${p.index}`;

// In-memory cache to avoid redundant fetches on tab switches
const _cache = {
    history: null,
    contestTracker: null,
    insights: null,
    lastInsightsFetch: 0,
    lastHistoryFetch: 0,
    lastTrackerFetch: 0,
    CACHE_TTL: 60000 // 60 seconds
};

document.addEventListener("DOMContentLoaded", () => {
    checkLoginState();
    initNavigation();
    initForms();
    initRevisit();

    document.getElementById("refresh-btn").addEventListener("click", () => {
        syncData();
    });

    document.getElementById("logout-btn").addEventListener("click", () => {
        logout();
    });

    document.getElementById("login-form").addEventListener("submit", (e) => {
        handleLogin(e);
    });
});

// Check if user is logged in
function checkLoginState() {
    const cachedHandle = localStorage.getItem("cf_handle");
    if (cachedHandle) {
        document_handle = cachedHandle;
        showAppScreen();
        initDashboard();
    } else {
        showLoginScreen();
    }
}

function showLoginScreen() {
    document.getElementById("login-screen").style.display = "flex";
    document.getElementById("app-container").style.display = "none";
}

function showAppScreen() {
    document.getElementById("login-screen").style.display = "none";
    document.getElementById("app-container").style.display = "flex";
}

// Handle Login Form Submission
function handleLogin(e) {
    e.preventDefault();
    const handleInput = document.getElementById("login-handle-input").value.trim();
    if (!handleInput) return;

    const submitBtn = document.getElementById("login-submit-btn");
    submitBtn.disabled = true;
    submitBtn.innerText = "Verifying Handle...";

    // Step 1: Verify handle via dashboard endpoint
    const dashPromise = fetch(`${API_BASE_URL}/api/dashboard?handle=${enc(handleInput)}&tz=${TZ}`)
        .then(async res => {
            if (!res.ok) {
                const e = await res.json().catch(() => ({}));
                throw new Error(e.detail || "API error");
            }
            return res.json();
        });

    // Step 2: Fire backfill in parallel (don't block on it)
    const backfillPromise = fetch(`${API_BASE_URL}/api/backfill/${enc(handleInput)}`)
        .then(res => res.json())
        .catch(() => null); // Non-critical, swallow errors

    submitBtn.innerText = "Loading Dashboard...";

    Promise.all([dashPromise, backfillPromise])
        .then(([dashData]) => {
            _sessionEpoch++;
            document_handle = dashData.cf_handle; // canonical casing from Codeforces
            localStorage.setItem("cf_handle", document_handle);
            _cache.history = null;
            _cache.contestTracker = null;
            _cache.insights = null;
            _cache.lastInsightsFetch = 0;
            _cache.lastHistoryFetch = 0;
            _cache.lastTrackerFetch = 0;
            resetRevisitUI();
            resetActiveSection();
            showAppScreen();
            renderDashboard(dashData);
            refreshRevisitSummary();
        })
        .catch(err => {
            console.error("Login error:", err);
            toast(err.message && err.message.includes("not found")
                ? "That Codeforces handle was not found."
                : "Could not reach Codeforces right now (" + err.message + "). Try again in a moment.", "err");
        })
        .finally(() => {
            submitBtn.disabled = false;
            submitBtn.innerText = "Enter Dashboard";
        });
}

function resetActiveSection() {
    document.querySelectorAll(".menu-btn").forEach(b =>
        b.classList.toggle("active", b.getAttribute("data-target") === "dashboard-section"));
    document.querySelectorAll(".content-section").forEach(sec =>
        sec.classList.toggle("active", sec.id === "dashboard-section"));
}

// Logout
function logout() {
    _sessionEpoch++;
    localStorage.removeItem("cf_handle");
    document_handle = "";
    _cache.history = null;
    _cache.contestTracker = null;
    _cache.insights = null;
    _cache.lastInsightsFetch = 0;
    _cache.lastHistoryFetch = 0;
    _cache.lastTrackerFetch = 0;
    resetRevisitUI();
    resetActiveSection();
    showLoginScreen();
    
    // Clear display values
    const setText = (id, v) => { const el = document.getElementById(id); if (el) el.innerText = v; };
    const setHtml = (id, v) => { const el = document.getElementById(id); if (el) el.innerHTML = v; };
    setText("cf-handle-display", "-");
    const av = document.getElementById("avatar-img");
    if (av) av.hidden = true;
    setText("header-sub", "");
    const rank = document.getElementById("rank-badge-display");
    if (rank) { rank.innerText = "newbie"; rank.className = "rank-badge"; }
    setText("stat-rating", "-");
    setText("stat-solved-today", "0");
    setText("stat-avg-diff", "0");
    setText("stat-max-rating", "-");
    setText("stat-max-rank", "");
    setText("stat-week", "0");
    setText("subs-title", "Submissions Today");
    setHtml("sub-stats-badges", '<span class="badge ac-badge">AC: 0</span><span class="badge wa-badge">WA: 0</span>');
    setHtml("submissions-list-display", '<li class="empty-list-msg">Sync to view your submissions today.</li>');
    setHtml("history-timeline-list", '<p class="empty-list-msg">No historical activity logged yet.</p>');
    setHtml("history-detail-content", '<p class="empty-list-msg">Click on any day in the activity timeline to inspect the details.</p>');
    setText("history-detail-date", "Select a day");
    setHtml("insights-body", '<p class="empty-list-msg">Open this tab to load insights.</p>');
    setHtml("upsolve-list-display", '<p class="empty-list-msg">Loading upsolve tracking...</p>');
    const qf = document.getElementById("quick-log-form");
    if (qf) qf.reset();
    const ff = document.getElementById("full-log-form");
    if (ff) ff.reset();
    const refreshBtn = document.getElementById("refresh-btn");
    if (refreshBtn) { refreshBtn.disabled = false; refreshBtn.classList.remove("loading"); }
    setText("refresh-label", "Sync from Codeforces");
}

// Sidebar Navigation
function initNavigation() {
    const menuButtons = document.querySelectorAll(".menu-btn");
    const sections = document.querySelectorAll(".content-section");

    menuButtons.forEach(btn => {
        btn.addEventListener("click", () => {
            const targetId = btn.getAttribute("data-target");

            // Update active state in menu
            menuButtons.forEach(b => b.classList.remove("active"));
            btn.classList.add("active");

            // Update active section
            sections.forEach(sec => {
                sec.classList.remove("active");
                if (sec.id === targetId) {
                    sec.classList.add("active");
                }
            });

            // Load data specific to the section
            if (targetId === "history-section" && document_handle) {
                loadHistory();
            } else if (targetId === "revisit-section" && document_handle) {
                loadRevisit();
            } else if (targetId === "insights-section" && document_handle) {
                loadInsights();
            } else if (targetId === "upsolve-section" && document_handle) {
                loadUpsolveTracker();
            }
        });
    });
}

// Initial dashboard load
function initDashboard() {
    if (!document_handle) return;
    const epoch = _sessionEpoch;
    const handle = document_handle;
    refreshRevisitSummary();
    
    fetch(`${API_BASE_URL}/api/dashboard?handle=${enc(handle)}&tz=${TZ}`)
        .then(res => {
            if (!res.ok) throw new Error("Failed to load dashboard data");
            return res.json();
        })
        .then(data => {
            if (epoch !== _sessionEpoch || handle !== document_handle) return;
            if (data.cf_handle && data.cf_handle !== document_handle) {
                document_handle = data.cf_handle;
                localStorage.setItem("cf_handle", document_handle);
            }
            renderDashboard(data);
        })
        .catch(err => {
            console.error("Dashboard error:", err);
        });
}

// Full Sync from Codeforces API
function syncData() {
    if (!document_handle) return;
    const epoch = _sessionEpoch;
    const handle = document_handle;

    const refreshBtn = document.getElementById("refresh-btn");
    refreshBtn.disabled = true;
    refreshBtn.classList.add("loading");
    document.getElementById("refresh-label").innerText = "Syncing...";

    fetch(`${API_BASE_URL}/api/dashboard?handle=${enc(handle)}&tz=${TZ}`)
        .then(res => {
            if (!res.ok) throw new Error("Sync failed");
            return res.json();
        })
        .then(data => {
            if (epoch !== _sessionEpoch || handle !== document_handle) return;
            if (data.cf_handle && data.cf_handle !== document_handle) {
                document_handle = data.cf_handle;
                localStorage.setItem("cf_handle", document_handle);
            }
            renderDashboard(data);
            toast("Synced with Codeforces");
        })
        .catch(err => {
            if (epoch !== _sessionEpoch || handle !== document_handle) return;
            console.error("Sync error:", err);
            toast("Sync failed. Codeforces may be busy, try again shortly.", "err");
        })
        .finally(() => {
            if (epoch !== _sessionEpoch) return;
            refreshBtn.disabled = false;
            refreshBtn.classList.remove("loading");
            document.getElementById("refresh-label").innerText = "Sync from Codeforces";
        });
}

// Render dashboard stats and submissions
function renderDashboard(data) {
    document.getElementById("cf-handle-display").innerText = data.cf_handle;
    
    const av = document.getElementById("avatar-img");
    if (data.avatar) { av.src = data.avatar; av.hidden = false; } else { av.hidden = true; }
    document.getElementById("header-sub").innerText = [data.organization, data.country,
        data.contribution ? `contribution ${data.contribution > 0 ? "+" : ""}${data.contribution}` : "",
        data.friend_of ? `${data.friend_of} friends` : ""].filter(Boolean).join(" · ");

    const rankDisplay = document.getElementById("rank-badge-display");
    rankDisplay.innerText = data.rank;
    rankDisplay.className = `rank-badge ${data.rank.toLowerCase().replace(/ /g, "-")}`;

    document.getElementById("stat-rating").innerText = data.rating || "Unrated";
    document.getElementById("stat-solved-today").innerText = data.accepted_today;
    document.getElementById("stat-avg-diff").innerText = data.average_difficulty_today || "0";
    document.getElementById("stat-max-rating").innerText = data.max_rating || "-";
    document.getElementById("stat-max-rank").innerText = data.max_rank || "";
    document.getElementById("stat-week").innerText = data.solved_last_7d ?? 0;

    // Render Submissions Today
    const subList = document.getElementById("submissions-list-display");
    subList.innerHTML = "";

    const todayStr = data.today || localDay(Date.now() / 1000);
    const todaySubs = data.recent_submissions.filter(sub => localDay(sub.creationTimeSeconds) === todayStr);

    // AC / WA counts come directly from the backend dashboard response
    const acCount = data.accepted_today || 0;
    const waCount = data.wa_today || 0;

    const statsBadges = document.getElementById("sub-stats-badges");
    statsBadges.innerHTML = `
        <span class="badge ac-badge">AC: ${acCount}</span>
        <span class="badge wa-badge">WA: ${waCount}</span>
    `;

    document.getElementById("subs-title").innerText = todaySubs.length ? "Submissions Today" : "Latest Activity";
    const shown = todaySubs.length ? todaySubs : data.recent_submissions.slice(0, 10);
    if (shown.length === 0) {
        subList.innerHTML = '<li class="empty-list-msg">No submissions yet. Go solve something!</li>';
        return;
    }
    if (!todaySubs.length) {
        subList.innerHTML = '<li class="activity-note">Nothing submitted today yet. Here are your most recent submissions.</li>';
    }

    shown.forEach(sub => {
        const li = document.createElement("li");
        li.className = "submission-item";

        const prob = sub.problem;
        const verdict = sub.verdict === "OK" ? "ok" : "wa";
        const VSHORT = {WRONG_ANSWER: "WA", TIME_LIMIT_EXCEEDED: "TLE", RUNTIME_ERROR: "RE", COMPILATION_ERROR: "CE", MEMORY_LIMIT_EXCEEDED: "MLE", TESTING: "Testing"};
        const verdictText = sub.verdict === "OK" ? "AC" : (VSHORT[sub.verdict] || sub.verdict || "?");
        const probRating = prob.rating ? `[${prob.rating}]` : "";

        li.innerHTML = `
            <div class="sub-left">
                <span class="sub-title"><a href="${cfLink(prob)}" target="_blank" rel="noopener" style="color:inherit;text-decoration:none">${esc(prob.name)}</a> ${probRating}</span>
                <span class="sub-meta">Problem: ${esc(prob.contestId)}${esc(prob.index)} <span class="when">· ${timeAgo(sub.creationTimeSeconds)}</span></span>
            </div>
            <span class="sub-verdict ${verdict}">${esc(verdictText)}</span>
        `;
        subList.appendChild(li);
    });
}

// Form Handlers
function initForms() {
    const quickForm = document.getElementById("quick-log-form");
    const fullForm = document.getElementById("full-log-form");

    const handleFormSubmit = (e, prefix) => {
        e.preventDefault();

        const problemId = document.getElementById(`${prefix}-problem-id`).value;
        const problemTitle = document.getElementById(`${prefix}-problem-title`).value;
        const ratingVal = document.getElementById(`${prefix}-rating`).value;
        const status = document.getElementById(`${prefix}-status`).value;
        const mistakeCategory = document.getElementById(`${prefix}-mistake`).value;
        const customNotes = document.getElementById(`${prefix}-notes`).value;
        const solvedDate = localDay(Date.now() / 1000);

        const payload = {
            handle: document_handle,
            problem_id: problemId,
            problem_title: problemTitle,
            rating: ratingVal ? parseInt(ratingVal) : null,
            status: status,
            mistake_category: mistakeCategory || null,
            custom_notes: customNotes || null,
            solved_date: solvedDate
        };

        fetch(`${API_BASE_URL}/api/logs`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(payload)
        })
        .then(res => {
            if (!res.ok) throw new Error("Failed to save log");
            return res.json();
        })
        .then(data => {
            toast("Reflection saved");
            e.target.reset();
            
            // Redirect to dashboard or load history
            if (prefix === "full") {
                document.querySelector('[data-target="dashboard-section"]').click();
            } else {
                syncData(); // Reload stats to count local log
            }
        })
        .catch(err => {
            console.error("Error saving log:", err);
            toast("Could not save the log (is the database up?)", "err");
        });
    };

    quickForm.addEventListener("submit", (e) => handleFormSubmit(e, "log"));
    fullForm.addEventListener("submit", (e) => handleFormSubmit(e, "full"));
}

// History Loader
function loadHistory() {
    const timeline = document.getElementById("history-timeline-list");
    
    // Use cached data if fresh enough
    const now = Date.now();
    if (_cache.history && (now - _cache.lastHistoryFetch) < _cache.CACHE_TTL) {
        renderHistoryTimeline(_cache.history);
        return;
    }
    
    timeline.innerHTML = '<p class="empty-list-msg">Loading history...</p>';
    const epoch = _sessionEpoch;
    const handle = document_handle;

    fetch(`${API_BASE_URL}/api/history?handle=${enc(handle)}`)
        .then(res => {
            if (!res.ok) throw new Error("Failed to load history");
            return res.json();
        })
        .then(data => {
            if (epoch !== _sessionEpoch || handle !== document_handle) return;
            _cache.history = data;
            _cache.lastHistoryFetch = Date.now();
            renderHistoryTimeline(data);
        })
        .catch(err => {
            if (epoch !== _sessionEpoch || handle !== document_handle) return;
            console.error("History loading error:", err);
            timeline.innerHTML = '<p class="empty-list-msg">Failed to load history.</p>';
        });
}

function renderHistoryTimeline(data) {
    const timeline = document.getElementById("history-timeline-list");
    timeline.innerHTML = "";
    if (data.length === 0) {
        timeline.innerHTML = '<p class="empty-list-msg">No history cached in SQLite yet.</p>';
        return;
    }

    data.forEach((day, index) => {
        const div = document.createElement("div");
        div.className = `timeline-item ${index === 0 ? "active" : ""}`;
        div.dataset.date = day.date;
        div.innerHTML = `
            <span class="timeline-date">${esc(day.date)}</span>
            <span class="timeline-stats">${day.accepted_count} AC / ${day.wa_count || 0} WA | Avg: ${day.average_difficulty || 0}</span>
        `;

        div.addEventListener("click", () => {
            document.querySelectorAll(".timeline-item").forEach(item => item.classList.remove("active"));
            div.classList.add("active");
            loadDayDetails(day.date);
        });

        timeline.appendChild(div);
    });

    // Load details for first day initially
    loadDayDetails(data[0].date);
}

// Load Specific Day Details
function loadDayDetails(date) {
    const detailPanel = document.getElementById("history-detail-content");
    const detailDate = document.getElementById("history-detail-date");
    
    detailDate.innerText = date;
    detailPanel.innerHTML = '<p class="empty-list-msg">Loading day details...</p>';
    const epoch = _sessionEpoch;
    const handle = document_handle;

    fetch(`${API_BASE_URL}/api/history/${date}?handle=${enc(handle)}`)
        .then(res => {
            if (!res.ok) throw new Error("Failed to load day details");
            return res.json();
        })
        .then(data => {
            if (epoch !== _sessionEpoch || handle !== document_handle) return;
            detailPanel.innerHTML = "";
            const stats = data.stats || { accepted_count: 0, average_difficulty: 0 };
            
            // Stats Row
            const statsRow = document.createElement("div");
            statsRow.className = "detail-stat-row";
            statsRow.innerHTML = `
                <div class="detail-badge"><strong>Solved Count:</strong> ${stats.accepted_count}</div>
                <div class="detail-badge"><strong>Wrong Attempts:</strong> ${stats.wa_count || 0}</div>
                <div class="detail-badge"><strong>Average Difficulty:</strong> ${stats.average_difficulty || "N/A"}</div>
            `;
            detailPanel.appendChild(statsRow);

            if ((data.solved_problems || []).length) {
                const sp = document.createElement("ul");
                sp.className = "prob-list";
                sp.innerHTML = data.solved_problems.map(p =>
                    `<li><span>${esc(p.id)} - ${esc(p.name)}<span class="tags">${esc((p.tags || []).join(", "))}</span></span><span class="pill">${p.rating || "unrated"}</span></li>`).join("");
                detailPanel.appendChild(sp);
            }

            // Logged Problems
            const probTitle = document.createElement("h3");
            probTitle.className = "detail-section-title";
            probTitle.innerText = "Reflection & Mistake Logs";
            detailPanel.appendChild(probTitle);

            const logsList = document.createElement("ul");
            logsList.className = "detail-mistakes-list";

            if (data.logs.length === 0) {
                detailPanel.innerHTML += '<p class="empty-list-msg">No manual reflection logs created for this date.</p>';
                return;
            }

            data.logs.forEach(log => {
                const li = document.createElement("li");
                li.className = "detail-mistake-item";
                
                const mistakeName = log.mistake_category ? log.mistake_category.replace(/_/g, " ").toLowerCase() : "none";
                const mistakeClass = log.mistake_category ? log.mistake_category.toLowerCase() : "none";
                const statusBadge = log.status === "AC" ? '<span class="sub-verdict ok">AC</span>' : `<span class="sub-verdict wa">${esc(log.status)}</span>`;
                const ratingBadge = log.rating ? `<span class="badge">[${log.rating}]</span>` : "";

                li.innerHTML = `
                    <div class="mistake-header-row">
                        <strong>${esc(log.problem_id)} - ${esc(log.problem_title)} ${ratingBadge}</strong>
                        ${statusBadge}
                    </div>
                    <div class="mistake-header-row" style="margin-bottom: 12px;">
                        <span class="mistake-badge ${esc(mistakeClass)}">${esc(mistakeName)}</span>
                    </div>
                    <p class="mistake-notes">"${esc(log.custom_notes || "No custom notes recorded.")}"</p>
                `;
                logsList.appendChild(li);
            });

            detailPanel.appendChild(logsList);
        })
        .catch(err => {
            if (epoch !== _sessionEpoch || handle !== document_handle) return;
            console.error("Day details error:", err);
            detailPanel.innerHTML = '<p class="empty-list-msg">Failed to load day details.</p>';
        });
}

// Load Upsolve Tracker (now Contest Tracker)
function loadUpsolveTracker() {
    const container = document.getElementById("upsolve-list-display");
    
    // Use cached data if fresh enough
    const now = Date.now();
    if (_cache.contestTracker && (now - _cache.lastTrackerFetch) < _cache.CACHE_TTL) {
        renderContestTracker(_cache.contestTracker);
        return;
    }
    
    container.innerHTML = skeleton(5);
    const epoch = _sessionEpoch;
    const handle = document_handle;

    fetch(`${API_BASE_URL}/api/contests/tracker?handle=${enc(handle)}`)
        .then(res => {
            if (!res.ok) throw new Error("Failed to load contest tracker");
            return res.json();
        })
        .then(data => {
            if (epoch !== _sessionEpoch || handle !== document_handle) return;
            _cache.contestTracker = data;
            _cache.lastTrackerFetch = Date.now();
            renderContestTracker(data);
        })
        .catch(err => {
            if (epoch !== _sessionEpoch || handle !== document_handle) return;
            console.error("Contest tracker error:", err);
            container.innerHTML = '<p class="empty-list-msg">Failed to load contest tracking data.</p>';
        });
}

function renderContestTracker(data) {
    const container = document.getElementById("upsolve-list-display");
    container.innerHTML = "";
    if (data.length === 0) {
        container.innerHTML = '<p class="empty-list-msg">No contest data available.</p>';
        return;
    }

    data.forEach(contest => {
        const div = document.createElement("div");
        const partTypeClass = contest.participation_type ? contest.participation_type.toLowerCase() : "unattempted";
        div.className = `upsolve-item participation-${partTypeClass}`;

        let statusClass = "not-attempted";
        if (contest.c_status === "Solved") statusClass = "solved";
        else if (contest.c_status === "Upsolved") statusClass = "upsolved";
        else if (contest.c_status === "Attempted but Failed") statusClass = "failed";

        div.innerHTML = `
            <div class="upsolve-left">
                <span class="upsolve-title"><a href="https://codeforces.com/contest/${contest.contest_id}" target="_blank" rel="noopener" style="color:inherit;text-decoration:none">${esc(contest.contest_name)}</a> (#${contest.contest_id})</span>
                <span class="upsolve-meta">Participation: <strong>${esc(contest.participation_type)}</strong> | Solved ${contest.solved_count}${contest.total_problems ? "/" + contest.total_problems : ""}</span>
                <div class="prob-chips">${(contest.problems || []).map(p =>
                    `<span class="chip ${p.status.toLowerCase()}" title="${esc(p.status.replace("_", " ").toLowerCase())}">${esc(p.index)}${p.rating ? " · " + p.rating : ""}</span>`).join("")}</div>
            </div>
            <span class="upsolve-status ${statusClass}">C: ${esc(contest.c_status)}</span>
        `;
        container.appendChild(div);
    });
}


// ---------------------------------------------------------------- Insights
function loadInsights() {
    const body = document.getElementById("insights-body");
    if (_cache.insights && (Date.now() - _cache.lastInsightsFetch) < _cache.CACHE_TTL * 5) {
        renderInsights(_cache.insights);
        return;
    }
    body.innerHTML = '<p class="empty-list-msg">Crunching your full submission history...</p>' + skeleton(6);
    const epoch = _sessionEpoch;
    const handle = document_handle;
    fetch(`${API_BASE_URL}/api/insights?handle=${enc(handle)}&tz=${TZ}`)
        .then(async res => {
            if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail || "failed");
            return res.json();
        })
        .then(d => {
            if (epoch !== _sessionEpoch || handle !== document_handle) return;
            _cache.insights = d; _cache.lastInsightsFetch = Date.now(); renderInsights(d);
        })
        .catch(err => {
            if (epoch !== _sessionEpoch || handle !== document_handle) return;
            console.error("Insights error:", err);
            body.innerHTML = `<p class="empty-list-msg">Failed to load insights: ${esc(err.message)}</p>`;
        });
}

function barRows(rows, labelKey, valueKey, fmt, cls) {
    const max = Math.max(1, ...rows.map(r => r[valueKey]));
    return rows.map(r => `<div class="bar-row"><span class="lbl" title="${esc(r[labelKey])}">${esc(r[labelKey])}</span>
        <div class="bar-track"><div class="bar-fill ${cls ? cls(r) : ""}" style="width:${(100 * r[valueKey] / max).toFixed(1)}%"></div></div>
        <span class="val">${esc(fmt ? fmt(r) : r[valueKey])}</span></div>`).join("");
}

function ratingChart(points) {
    if (points.length < 2) return '<p class="empty-list-msg">Not enough rated contests yet.</p>';
    const W = 640, H = 220, L = 36, R = 10, T = 10, B = 22;
    const ts = points.map(p => p.t), rs = points.map(p => p.r);
    const x0 = Math.min(...ts), x1 = Math.max(...ts);
    const lo = Math.floor((Math.min(...rs) - 50) / 100) * 100, hi = Math.ceil((Math.max(...rs) + 50) / 100) * 100;
    const X = t => L + (W - L - R) * (t - x0) / Math.max(1, x1 - x0);
    const Y = r => T + (H - T - B) * (1 - (r - lo) / Math.max(1, hi - lo));
    const step = Math.max(100, Math.ceil((hi - lo) / 4 / 100) * 100);
    let grid = "";
    for (let r = lo; r <= hi; r += step) grid += `<line class="grid" x1="${L}" x2="${W - R}" y1="${Y(r)}" y2="${Y(r)}"/><text x="${L - 6}" y="${Y(r) + 3}" text-anchor="end">${r}</text>`;
    const yrs = [];
    for (let y = new Date(x0 * 1000).getFullYear() + 1; y <= new Date(x1 * 1000).getFullYear(); y++) {
        const t = Date.UTC(y, 0, 1) / 1000;
        yrs.push(`<text x="${X(t)}" y="${H - 6}" text-anchor="middle">${y}</text>`);
    }
    const path = points.map((p, i) => `${i ? "L" : "M"}${X(p.t).toFixed(1)},${Y(p.r).toFixed(1)}`).join("");
    const dots = points.map(p => `<circle cx="${X(p.t).toFixed(1)}" cy="${Y(p.r).toFixed(1)}" r="6" fill="transparent"><title>${esc(p.c)}\nRating ${p.r} (${p.d >= 0 ? "+" : ""}${p.d}) · rank ${p.rank}</title></circle>`).join("");
    return `<svg class="chart-svg" viewBox="0 0 ${W} ${H}" role="img" aria-label="Rating over time">${grid}${yrs.join("")}
        <path d="${path}" fill="none" stroke="var(--accent-blue)" stroke-width="2" stroke-linejoin="round"/>${dots}</svg>`;
}

function heatmap(days) {
    const mx = Math.max(1, ...days.map(d => d.ac));
    const lvl = n => n === 0 ? "" : n <= mx * 0.25 ? "l1" : n <= mx * 0.5 ? "l2" : n <= mx * 0.75 ? "l3" : "l4";
    // pad so the first column starts on Monday
    const first = new Date(days[0].date + "T00:00:00Z").getUTCDay();
    const pad = (first + 6) % 7;
    return `<div class="heat" role="img" aria-label="Accepted submissions per day, last 26 weeks">${"<i style='visibility:hidden'></i>".repeat(pad)}${
        days.map(d => `<i class="${lvl(d.ac)}" title="${d.date}: ${d.ac} AC"></i>`).join("")}</div>`;
}

function renderInsights(d) {
    const t = d.totals, r = d.rating, st = d.streak;
    const kpi = (h, v, s) => `<div class="ins-kpi"><h4>${h}</h4><div class="v">${v}</div><div class="s">${s || ""}</div></div>`;
    const sign = n => (n >= 0 ? "+" : "") + n;
    const dcls = n => n >= 0 ? "delta-up" : "delta-down";
    let html = '<div class="ins-grid">' +
        kpi("Problems solved", t.solved, `${t.solved_in_contest} during live contests`) +
        kpi("Last 30 days", t.solved_last_30d, t.avg_rating_last_30d ? `avg difficulty ${t.avg_rating_last_30d}` : "") +
        kpi("Streak", `${st.current}d`, `longest ${st.longest}d`) +
        kpi("First-try solves", `${t.first_try_rate}%`, `AC rate ${t.ac_rate}% of ${t.submissions} subs`) +
        (r.contests ? kpi("Last contest", `<span class="${dcls(r.last_delta)}">${sign(r.last_delta)}</span>`, esc(r.last_contest)) : "") +
        (r.contests ? kpi("Last 5 contests", `<span class="${dcls(r.avg_delta_last5)}">${sign(r.avg_delta_last5)}</span>`, `avg change · ${r.positive_rate}% positive overall`) : "") +
        kpi("Unfinished", t.attempted_unsolved, "attempted, never solved") +
        (t.hardest ? kpi("Hardest solved", t.hardest.rating, esc(t.hardest.id + " " + t.hardest.name)) : "") +
        '</div>';
    if (t.history_truncated) html += '<p class="sync-note">Very large history: analysis covers your most recent 10,000 submissions.</p>';

    html += `<div class="ins-card"><h3>Rating trajectory</h3><p class="hint">${r.contests} rated contests · peak ${r.peak || "-"} · best gain ${r.best_gain ? sign(r.best_gain.delta) : "-"} · best rank ${r.best_rank || "-"}. Hover a point for details.</p>${ratingChart(r.points || [])}</div>`;

    html += `<div class="ins-card"><h3>Consistency</h3><p class="hint">Accepted submissions per day, last 26 weeks.</p>${heatmap(d.heatmap)}</div>`;

    const wk = d.weekly, wmax = Math.max(1, ...wk.map(w => w.solved));
    const hmax = Math.max(1, ...d.hours);
    const days = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
    html += `<div class="ins-two">
        <div class="ins-card"><h3>Weekly volume</h3><p class="hint">New problems solved per week, last 12 weeks.</p>
            <div class="vbars">${wk.map(w => `<div style="height:${(100 * w.solved / wmax).toFixed(0)}%" title="Week of ${w.week_start}: ${w.solved} solved, avg ${w.avg_rating || "-"}"></div>`).join("")}</div>
            <div class="vlabels"><span>${wk[0].week_start}</span><span>this week</span></div></div>
        <div class="ins-card"><h3>When you submit</h3><p class="hint">Submissions by local hour.</p>
            <div class="vbars">${d.hours.map((h, i) => `<div style="height:${(100 * h / hmax).toFixed(0)}%" title="${i}:00 · ${h} submissions"></div>`).join("")}</div>
            <div class="vlabels"><span>0h</span><span>6h</span><span>12h</span><span>18h</span><span>23h</span></div></div></div>`;

    html += `<div class="ins-two">
        <div class="ins-card"><h3>Solved by difficulty</h3><p class="hint">${t.unrated_solved} unrated problems not shown.</p>${barRows(d.rating_dist, "rating", "count")}</div>
        <div class="ins-card"><h3>Weakest tags</h3><p class="hint">Lowest solve rate among tags you have tried 5+ times. Orange = under 60%.</p>
            ${d.weak_tags.length ? barRows(d.weak_tags, "tag", "solve_rate", r => `${r.solve_rate}% · ${r.solved}/${r.attempted}`, r => r.solve_rate < 60 ? "warn" : "") : '<p class="empty-list-msg">Not enough data.</p>'}</div></div>`;

    html += `<div class="ins-card"><h3>Tag breakdown</h3><p class="hint">Problems solved per tag (bar), with solve rate and average solved difficulty.</p>
        ${barRows(d.tags.slice(0, 15), "tag", "solved", r => `${r.solved} · ${r.solve_rate}%${r.avg_rating ? " · ~" + r.avg_rating : ""}`)}</div>`;

    const vmap = {OK: "Accepted", WRONG_ANSWER: "Wrong answer", TIME_LIMIT_EXCEEDED: "Time limit", RUNTIME_ERROR: "Runtime error", COMPILATION_ERROR: "Compile error", MEMORY_LIMIT_EXCEEDED: "Memory limit", CHALLENGED: "Hacked", IDLENESS_LIMIT_EXCEEDED: "Idleness"};
    html += `<div class="ins-two">
        <div class="ins-card"><h3>Verdicts</h3>${barRows(d.verdicts.map(v => ({...v, name: vmap[v.verdict] || v.verdict})), "name", "count")}</div>
        <div class="ins-card"><h3>Languages & participation</h3>${barRows(d.languages, "lang", "count")}
            <p class="hint" style="margin-top:10px">Accepted by mode: ${Object.entries(d.participation).map(([k, v]) => `${esc(k.toLowerCase())} ${v}`).join(" · ") || "-"}</p></div></div>`;

    if (d.mistake_categories.length) {
        html += `<div class="ins-card"><h3>Your logged mistakes</h3><p class="hint">From the reflection logs you saved here.</p>${
            barRows(d.mistake_categories.map(m => ({...m, name: m.category.replace(/_/g, " ").toLowerCase()})), "name", "count")}</div>`;
    }

    const plist = (list, extra) => list.length ? `<ul class="prob-list">${list.map(p =>
        `<li><span><a href="${cfLink(p)}" target="_blank" rel="noopener">${esc(p.id)} · ${esc(p.name)}</a><span class="tags">${esc((p.tags || []).join(", "))}</span></span>${extra(p)}</li>`).join("")}</ul>`
        : '<p class="empty-list-msg">Nothing here.</p>';
    html += `<div class="ins-two">
        <div class="ins-card"><h3>Unfinished business</h3><p class="hint">Most recently attempted problems you never solved. Good upsolve candidates.</p>${
            plist(d.stuck, p => `<span class="pill">${p.rating || "?"} · ${p.tries} tries</span>`)}</div>
        <div class="ins-card"><h3>Solve next</h3><p class="hint">Unsolved problems rated ${d.grind_zone.min}-${d.grind_zone.max}, favouring your weak tags, then popularity.</p>${
            plist(d.recommended, p => `<span class="pill ${p.targets_weak ? "weak" : ""}">${p.rating}${p.targets_weak ? " · weak tag" : ""}</span>`)}</div></div>`;

    document.getElementById("insights-body").innerHTML = html;
}


// ---------------------------------------------------------------- Revisit queue
function resetRevisitUI() {
    _revisitSeq++;
    const badge = document.getElementById("revisit-badge");
    const banner = document.getElementById("due-banner");
    const title = document.getElementById("due-banner-title");
    const list = document.getElementById("due-banner-list");
    const body = document.getElementById("revisit-body");
    const form = document.getElementById("revisit-form");
    if (badge) { badge.hidden = true; badge.innerText = "0"; }
    if (banner) banner.hidden = true;
    if (title) title.innerText = "";
    if (list) list.innerText = "";
    if (body) body.innerHTML = skeleton(2);
    if (form) {
        form.reset();
        const btn = form.querySelector('button[type="submit"]');
        if (btn) { btn.disabled = false; btn.innerText = "Add"; }
    }
}

function updateRevisitSummary(d) {
    const badge = document.getElementById("revisit-badge");
    const banner = document.getElementById("due-banner");
    const n = d && d.counts ? d.counts.due : 0;
    badge.hidden = n === 0;
    badge.innerText = n;
    banner.hidden = n === 0;
    if (n) {
        document.getElementById("due-banner-title").innerText = `${n} problem${n > 1 ? "s" : ""} due to revisit`;
        document.getElementById("due-banner-list").innerText = d.due.slice(0, 4).map(p => p.name).join(" · ") + (n > 4 ? ` · +${n - 4} more` : "");
    } else {
        document.getElementById("due-banner-title").innerText = "";
        document.getElementById("due-banner-list").innerText = "";
    }
}

function initRevisit() {
    document.getElementById("revisit-form").addEventListener("submit", (e) => {
        e.preventDefault();
        if (!document_handle) return;
        const epoch = _sessionEpoch;
        const handle = document_handle;
        const form = e.target;
        const btn = form.querySelector('button[type="submit"]');
        const url = document.getElementById("revisit-url").value.trim();
        const note = document.getElementById("revisit-note").value.trim();
        if (btn) { btn.disabled = true; btn.innerText = "Adding..."; }
        fetch(`${API_BASE_URL}/api/revisit`, {
            method: "POST", headers: {"Content-Type": "application/json"},
            body: JSON.stringify({handle, url, note: note || null, tz: TZ})
        })
        .then(async res => {
            const body = await res.json().catch(() => ({}));
            if (!res.ok) throw new Error(body.detail || "Could not add problem");
            return body;
        })
        .then(p => {
            if (epoch !== _sessionEpoch || handle !== document_handle) return;
            form.reset();
            toast(`${p.name} added. Due ${p.due_from} to ${p.due_until}.`);
            loadRevisit();
        })
        .catch(err => {
            if (epoch === _sessionEpoch && handle === document_handle) toast(err.message, "err");
        })
        .finally(() => {
            if (epoch === _sessionEpoch && handle === document_handle && btn) {
                btn.disabled = false;
                btn.innerText = "Add";
            }
        });
    });
    document.getElementById("due-banner-go").addEventListener("click", () =>
        document.querySelector('[data-target="revisit-section"]').click());
}

function revisitAction(id, action, btn = null) {
    if (!document_handle) return;
    const epoch = _sessionEpoch;
    const handle = document_handle;
    const card = btn && btn.closest ? btn.closest(".rv-card") : null;
    const actionBtns = card ? Array.from(card.querySelectorAll("[data-act]")) : (btn ? [btn] : []);
    actionBtns.forEach(b => { b.disabled = true; });
    const q = `handle=${enc(handle)}&tz=${TZ}`;
    const req = action === "delete"
        ? fetch(`${API_BASE_URL}/api/revisit/${id}?${q}`, {method: "DELETE"})
        : fetch(`${API_BASE_URL}/api/revisit/${id}/${action}?${q}`, {method: "POST"});
    req.then(async res => {
            if (!res.ok) {
                const body = await res.json().catch(() => ({}));
                throw new Error(body.detail || "Action failed (is the database up?)");
            }
        })
       .then(() => {
            if (epoch !== _sessionEpoch || handle !== document_handle) return;
            loadRevisit();
        })
       .catch(err => {
            if (epoch !== _sessionEpoch || handle !== document_handle) return;
            actionBtns.forEach(b => { b.disabled = false; });
            toast(err.message || "Action failed (is the database up?)", "err");
        });
}

function refreshRevisitSummary() {
    if (!document_handle) return;
    const epoch = _sessionEpoch;
    const seq = ++_revisitSeq;
    const handle = document_handle;
    fetch(`${API_BASE_URL}/api/revisit?handle=${enc(handle)}&tz=${TZ}`)
        .then(res => res.ok ? res.json() : null)
        .then(d => {
            if (epoch !== _sessionEpoch || seq !== _revisitSeq || handle !== document_handle) return;
            updateRevisitSummary(d);
        })
        .catch(() => {}); // DB may be down; the dashboard must still work
}

function loadRevisit() {
    if (!document_handle) return;
    const epoch = _sessionEpoch;
    const seq = ++_revisitSeq;
    const handle = document_handle;
    const body = document.getElementById("revisit-body");
    body.innerHTML = skeleton(2);
    fetch(`${API_BASE_URL}/api/revisit?handle=${enc(handle)}&tz=${TZ}`)
        .then(async res => {
            if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail || "failed");
            return res.json();
        })
        .then(d => {
            if (epoch !== _sessionEpoch || seq !== _revisitSeq || handle !== document_handle) return;
            updateRevisitSummary(d);
            renderRevisit(d);
        })
        .catch(err => {
            if (epoch !== _sessionEpoch || seq !== _revisitSeq || handle !== document_handle) return;
            body.innerHTML = `<div class="empty-state"><strong>Revisit list unavailable</strong>${esc(err.message)}</div>`;
        });
}

function rvRatingClass(r) {
    if (r >= 2400) return "r-gm";
    if (r >= 2100) return "r-master";
    if (r >= 1900) return "r-cm";
    if (r >= 1600) return "r-expert";
    if (r >= 1400) return "r-spec";
    if (r >= 1200) return "r-pupil";
    return "r-newbie";
}

function revisitCard(p, windowFrom = 5) {
    const when = p.state === "due" ? (p.days_left === 0 ? "due today (last day)" : `${p.days_left} day${p.days_left > 1 ? "s" : ""} left`)
        : p.state === "upcoming" ? `due ${p.due_from}`
        : p.state === "missed" ? `missed (ended ${p.due_until})`
        : `solved ${p.done_date}`;
    const isGroup = typeof p.url === "string" && p.url.startsWith("https://codeforces.com/group/");
    const isGym = !isGroup && p.contest_id >= 100000;
    const srcBadge = isGroup ? '<span class="rv-src group">Group</span>'
        : isGym ? '<span class="rv-src gym">Gym</span>' : "";
    const ratingBadge = p.rating ? `<span class="rv-rating ${rvRatingClass(p.rating)}">${esc(p.rating)}</span>` : "";
    const tagsHtml = (p.tags || []).slice(0, 3).map(t => `<span class="rv-tag">${esc(t)}</span>`).join("");
    const ageClamped = Math.max(0, Math.min(windowFrom, p.age_days));
    const pct = Math.max(0, Math.min(100, Math.round(100 * p.age_days / Math.max(1, windowFrom))));
    const labelName = esc(p.problem_id || p.name);
    const btns = p.state === "done"
        ? `<button type="button" class="btn-sm" data-act="reopen" data-id="${p.id}" aria-label="Reopen ${labelName}">Reopen</button>`
        : `${p.state === "due" ? `<a class="btn-sm go" href="${esc(p.url)}" target="_blank" rel="noopener">Solve</a>` : ""}
           ${p.state === "missed" ? `<button type="button" class="btn-sm" data-act="reopen" data-id="${p.id}" title="Restart the 5-7 day window from today" aria-label="Re-queue ${labelName}">Re-queue</button>` : ""}
           <button type="button" class="btn-sm" data-act="done" data-id="${p.id}" aria-label="Mark ${labelName} solved">Mark solved</button>`;
    return `<div class="rv-card ${p.state}">
        <div class="rv-main">
            <div class="rv-title-row">
                <a class="rv-title" href="${esc(p.url)}" target="_blank" rel="noopener">${esc(p.name)}</a>
                ${srcBadge}${ratingBadge}
            </div>
            <div class="rv-meta">
                <span>${esc(p.problem_id)} · added ${esc(p.added_date)}</span>
                ${tagsHtml}
            </div>
            ${p.note ? `<div class="rv-note">${esc(p.note)}</div>` : ""}
            ${p.state === "upcoming" ? `<div class="rv-progress-row"><div class="rv-progress" role="progressbar" aria-valuenow="${ageClamped}" aria-valuemin="0" aria-valuemax="${windowFrom}" aria-label="Days until due"><i style="width:${pct}%"></i></div><span class="rv-progress-lbl">day ${ageClamped}/${windowFrom}</span></div>` : ""}
        </div>
        <span class="rv-when">${esc(when)}</span>
        <div class="rv-actions">${btns}<button type="button" class="btn-sm danger" data-act="delete" data-id="${p.id}" aria-label="Remove ${labelName}">Remove</button></div>
    </div>`;
}

function renderRevisit(d) {
    const body = document.getElementById("revisit-body");
    const windowFrom = (d.window && d.window.from) || 5;
    const windowUntil = (d.window && d.window.until) || 7;
    const c = d.counts || {due: 0, upcoming: 0, missed: 0, done: 0};
    const statsHtml = `<div class="rv-stats">
        <div class="rv-stat due"><span class="lbl">Due now</span><span class="num">${c.due}</span></div>
        <div class="rv-stat upcoming"><span class="lbl">Upcoming</span><span class="num">${c.upcoming}</span></div>
        <div class="rv-stat missed"><span class="lbl">Missed</span><span class="num">${c.missed}</span></div>
        <div class="rv-stat done"><span class="lbl">Solved again</span><span class="num">${c.done}</span></div>
    </div>`;
    const block = (title, count, hint, list, emptyMsg) => `<div class="rv-section"><div class="rv-head"><h3>${title}</h3><span class="rv-count">${count}</span><span class="rv-hint">${hint}</span></div>${
        list.length ? list.map(p => revisitCard(p, windowFrom)).join("") : `<div class="empty-state">${emptyMsg}</div>`}</div>`;
    let html = statsHtml;
    html += block("Due now", c.due, `days ${windowFrom}-${windowUntil} after adding`, d.due,
        `<strong>Nothing due</strong>Problems appear here ${windowFrom} days after you add them.`);
    html += block("Upcoming", c.upcoming, "queued", d.upcoming, "<strong>Queue is empty</strong>Paste a problem link above to add one.");
    if (d.missed.length) html += block("Missed", c.missed, `past day ${windowUntil} · re-queue to restart`, d.missed, "");
    if (d.done.length) html += block("Solved again", c.done, `latest ${d.done.length}`, d.done, "");
    body.innerHTML = html;
    body.querySelectorAll("[data-act]").forEach(b => b.addEventListener("click", () => revisitAction(b.dataset.id, b.dataset.act, b)));
}
