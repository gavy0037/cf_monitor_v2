# 📊 Codeforces Progress Monitor

<div align="center">
  <img src="https://img.shields.io/badge/Python-3776AB?style=for-the-badge&logo=python&logoColor=white" alt="Python" />
  <img src="https://img.shields.io/badge/FastAPI-009688?style=for-the-badge&logo=fastapi&logoColor=white" alt="FastAPI" />
  <img src="https://img.shields.io/badge/SQLite-003B57?style=for-the-badge&logo=sqlite&logoColor=white" alt="SQLite" />
  <img src="https://img.shields.io/badge/HTML5-E34F26?style=for-the-badge&logo=html5&logoColor=white" alt="HTML5" />
  <img src="https://img.shields.io/badge/CSS3-1572B6?style=for-the-badge&logo=css3&logoColor=white" alt="CSS3" />
  <img src="https://img.shields.io/badge/JavaScript-F7DF1E?style=for-the-badge&logo=javascript&logoColor=black" alt="JavaScript" />
</div>

> **A sleek, full-stack dashboard to track daily Codeforces progress, log mistakes, and monitor upsolving habits.**

---

## ✨ Features

- **Real-Time Daily Dashboard**: Fetches data from the Codeforces API to display your current rating, daily accepted (AC) count, and wrong answer (WA) count.
- **Historical Progress Tracking**: Caches daily performance metrics in a local SQLite database, allowing you to review specific problem logs and statistics from any previous day.
- **Mistake & Reflection Logger**: A structured diary to categorize failed attempts (e.g., "Bailed Early", "Missed Greedy Property") and record key insights to prevent recurring errors.
- **Global Contest Tracker**: A highly optimized background sync worker constantly cross-references the official Codeforces contest list with your submission history to detect your exact participation type (Real, Virtual, Practice, or Unattempted) and color-codes your UI accordingly.
- **Persistent Multi-User Login**: Supports logging in with any Codeforces handle, caching the session locally, and separating historical data by user.

- **Insights tab**: rating trajectory, activity heatmap & streaks, weekly volume, solve-rate by tag with weak-tag detection, verdict/language mix, unfinished (never-solved) problems, and personalised "solve next" recommendations from `problemset.problems`.
- **Smarter Codeforces client**: throttled, cached (per-method TTL), retrying, with distinct "handle not found" vs "API unavailable" errors.

## 🛠️ Tech Stack

- **Backend**: FastAPI (Python) for high-performance RESTful API endpoints and seamless asynchronous integration with the Codeforces API.
- **Database**: SQLite managed via SQLAlchemy ORM for lightweight, configuration-free local data persistence.
- **Frontend**: Vanilla HTML5, CSS3, and ES6 JavaScript featuring a responsive, premium dark-mode UI with custom glassmorphism effects and flexbox layouts.

## 🚀 Getting Started

Follow these steps to run the monitor on your local machine.

### Prerequisites
- Python 3.8+ installed

### Installation

1. Clone the repository and navigate to the project folder:
```bash
git clone <your-repo-url>
cd cf_monitor
```

2. Install dependencies using `uv` (the fast Python package installer and resolver):
```bash
uv sync
```

3. Launch the FastAPI development server using `uv`:
```bash
uv run uvicorn main:app --reload
```

4. Open your web browser and navigate to:
`http://127.0.0.1:8000`

## 🧠 What I Learned

- **API Integration & Caching**: Engineered robust backend logic to seamlessly fetch and parse data from the Codeforces API, utilizing GZIP compression to reduce payload sizes by 90%.
- **Background Async Workers**: Implemented FastAPI `BackgroundTasks` to perform massive network syncs (like downloading the global contest list) silently in the background, ensuring the UI always renders instantly from the local cache without freezing the server.
- **PostgreSQL Database Management**: Designed and structured a relational schema using a Postgres database (via Supabase) to handle multi-user scenarios and daily time-series data aggregation.
- **Architectural Trade-offs**: Successfully navigated system design decisions by actively balancing the trade-offs between real-time API fetch speeds and local database caching to ensure a lightning-fast user experience.

## 👤 Author

**Gavy0037**
- Codeforces: [Gavy0037](https://codeforces.com/profile/Gavy0037)
