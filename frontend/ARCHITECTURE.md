# APEX — Frontend Architecture & Utility Reference

Internal reference for the APEX dashboard (RP Tech India). Maps every utility to the exact
file that implements it, and documents the two distinct ways data travels between the
browser, the Next.js layer, and the Python backend on `:8005`.

> Generated from a read-through of this repository. The Python backend itself is not in this
> repo, so its internals (LLM prompt routing, SAP HANA queries, PDF parsing) are inferred from
> what the frontend sends and expects back — these diagrams document the *contract*, not that
> backend's implementation.

---

## Table of contents

1. [Tech stack](#1-tech-stack)
2. [System map](#2-system-map)
3. [Two ways data reaches the backend](#3-two-ways-data-reaches-the-backend)
4. [Authentication & role gate](#4-authentication--role-gate)
5. [Client state](#5-client-state--why-nothing-resets-when-you-switch-tabs)
6. [File map](#6-file-map--where-each-utility-lives)
7. [Utility deep dives](#7-utility-deep-dives)
   - [AI Assistant (chat)](#71-ai-assistant--5-chat-channels)
   - [PDF / Invoice Extractor](#72-universal-pdf--invoice-extractor)
   - [My Files & Projects](#73-my-files--projects)
   - [Parquet Converter](#74-parquet-converter)
   - [Inventory Hub (PO Tracker)](#75-inventory-hub--po-tracker)
   - [Sales Intelligence](#76-sales-intelligence)
   - [Profile](#77-profile)
   - [Auth pages](#78-auth-pages)
8. [Backend endpoint index](#8-backend-endpoint-index)

---

## 1. Tech stack

| Layer | Technology | Used for |
|---|---|---|
| Framework | `next@16.2.6`, `react@19.2.4` | App Router — every page under `app/` is a route; Next API routes double as the backend-for-frontend |
| Auth | `next-auth@4` (Credentials provider, JWT strategy) | Session cookie carries email, role, brands, SAP profile fields — no server DB session lookup after login |
| Styling | Inline styles + Tailwind v4 (`tailwindcss`, `tw-animate-css`) + `shadcn`/`radix-ui` primitives | `components/ui/*.jsx` (button, input, label) are the only shadcn-generated atoms in use |
| Theme | `next-themes` | Light/dark class on `<html>`, wired in `app/providers.js` |
| Markdown | `react-markdown` | Renders AI chat replies |
| Spreadsheets (client) | `xlsx` | Parses CSV/Excel entirely in-browser for the Parquet Converter's small-file path |
| Analytical engine (client) | `@duckdb/duckdb-wasm` + `public/duckdb/*.wasm` | Runs SQL (COPY TO PARQUET, SUMMARIZE, paginated SELECT) inside a Web Worker, no server round trip |
| HTTP client (server-side) | `undici` Agent, see `lib/backendAgent.js` | Disables Node's default 5-minute header/body timeout so long LLM generations don't get killed mid-stream |
| Backend (inferred) | Python service on `localhost:8005` (`BACKEND_URL`) | Auth, LLM orchestration, SAP HANA queries, PDF/Excel parsing (pandas/pyarrow), file storage — see §8 |
| LLM runtime (inferred) | Ollama, models `qwen2.5:72b` and `mistral:7b` | Selected per-request from the model picker in chat; backend proxies generation and streams tokens back as SSE |
| Data warehouse | SAP HANA | Live source for Sales Intelligence and the "SAP Data" chat channel |

---

## 2. System map

Four tiers: the browser (React + client-only engines), the Next.js server (pages, BFF API
routes, edge middleware, rewrite proxy), the Python backend, and the systems it depends on.

```mermaid
flowchart TB
  subgraph BROWSER["Browser — React 19"]
    UI["Dashboard pages<br/>(app/dashboard/**)"]
    CTX["Context providers<br/>(app/providers.js)<br/>Chat · PO Tracker · Project Chat"]
    DUCK["DuckDB-WASM engine<br/>(Web Worker, in-browser SQL)"]
  end

  subgraph NEXT["Next.js server"]
    MW["middleware.js<br/>edge RBAC gate"]
    API["app/api/** routes<br/>(BFF: session-checked)"]
    RW["next.config.mjs rewrites<br/>(direct proxy, no session check)"]
  end

  subgraph PY["Python backend — :8005"]
    AUTH["/auth/*"]
    ASSIST["/assistant/* (LLM orchestration)"]
    FILEHUB["/filehub/*, /projects/*"]
    PDFX["/pdf-extractor/*"]
    POX["/po-tracker/*"]
    PARQ["/parquet/* (pandas + pyarrow)"]
    SALES["/sales/*"]
  end

  subgraph EXT["External systems"]
    HANA[("SAP HANA")]
    LLM["Ollama runtime<br/>qwen2.5:72b · mistral:7b"]
    STORE[("File storage<br/>uploads + parquet cache")]
  end

  UI --> CTX
  UI -- "in-browser only" --> DUCK
  CTX -- "fetch(/api/..., credentials:include)" --> API
  UI -- "fetch(/pdf-extractor/..., /po-tracker/..., /parquet/...)" --> RW
  API -- "getServerSession() + X-User-Email header" --> ASSIST
  API --> FILEHUB
  API --> SALES
  RW -- "cookie forwarded as-is" --> PDFX
  RW --> POX
  RW --> PARQ
  MW -.->|"blocks /dashboard/sales, /api/sales<br/>by role"| UI
  ASSIST --> LLM
  SALES --> HANA
  PDFX --> LLM
  FILEHUB --> STORE
  PARQ --> STORE
```

Note the split under **Next.js server**: some utilities go through session-checked API
routes, others go straight through a rewrite proxy that never touches NextAuth. That
distinction matters — see §3.

---

## 3. Two ways data reaches the backend

Every utility uses one of these two paths. Knowing which one applies tells you where auth is
enforced and what headers the backend actually receives.

### A. Authenticated BFF — `app/api/**`

Used by: chat/assistant, filehub, projects, sales cells. The Next.js route itself is the
security boundary — it reads the JWT session server-side and re-issues the call to Python
with an `X-User-Email` (and for sales, `X-User-Role`/`X-User-Brands`) header. The backend
never sees a cookie, only a trusted identity header injected by code the browser can't touch.

```mermaid
sequenceDiagram
  participant B as Browser
  participant N as Next API route<br/>(app/api/.../route.js)
  participant P as Python backend :8005
  B->>N: fetch("/api/assistant/stream",<br/>credentials:"include")
  N->>N: getServerSession(authOptions)
  alt no session
    N-->>B: 401 / SSE error event
  else session valid
    N->>P: POST /assistant/stream<br/>header X-User-Email
    P-->>N: text/event-stream (token chunks)
    N-->>B: proxied SSE stream (Next Response.body passthrough)
  end
```

### B. Direct rewrite proxy — `next.config.mjs`

Used by: PDF Extractor, PO Tracker / Inventory Hub, Parquet Converter, and the raw auth
endpoints called from the landing/forgot/reset pages. `next.config.mjs` rewrites paths like
`/pdf-extractor/:path*` and `/po-tracker/:path*` straight to `http://localhost:8005/...` —
Next.js never runs `getServerSession` on these; whatever cookie the browser sends goes
through unexamined.

```mermaid
sequenceDiagram
  participant B as Browser
  participant R as next.config.mjs<br/>rewrite (no auth code runs)
  participant P as Python backend :8005
  B->>R: fetch("/po-tracker/upload-report",<br/>FormData, credentials:"include")
  R->>P: forwarded verbatim to<br/>http://localhost:8005/po-tracker/upload-report
  P-->>B: JSON (aging / priority / branch-transfer report)
```

These calls use relative paths (`/pdf-extractor/...`, not an absolute backend URL), which is
what makes the rewrite kick in — contrast with §7.8, where auth pages fetch the backend's
absolute URL directly from the browser, bypassing Next entirely.

---

## 4. Authentication & role gate

`app/api/auth/[...nextauth]/route.js` defines the whole scheme; `middleware.js` enforces the
one role-gated area.

```mermaid
sequenceDiagram
  participant U as User (app/page.js)
  participant NA as NextAuth<br/>(CredentialsProvider.authorize)
  participant P as Python backend
  participant MW as middleware.js

  U->>NA: signIn("credentials", {email, password})
  NA->>P: POST /auth/verify-password
  P-->>NA: {success, role, brands, designation}
  NA->>P: POST /auth/employee-profile
  P-->>NA: {userid, sapid, company, products, branches, mgrcodes}
  NA-->>U: JWT session cookie (all fields embedded in the token)
  U->>MW: request to /dashboard/sales or /api/sales/*
  MW->>MW: getToken() → check role ∈ {admin, manager, sales, sales_manager, MD, developer, tester}
  alt allowed role
    MW-->>U: NextResponse.next()
  else disallowed role
    MW-->>U: redirect → /dashboard?access=denied
  end
```

Every other `/dashboard/*` route only checks `status === "authenticated"` client-side in
`app/dashboard/layout.js` — the edge middleware's `matcher` is scoped to
`/dashboard/sales/:path*` and `/api/sales/:path*` only.

---

## 5. Client state — why nothing resets when you switch tabs

Chat, PO Tracker, and Parquet Converter state all live in providers mounted once at the app
root (`app/providers.js`), not inside the page component — so navigating away and back never
unmounts an in-flight upload or a streaming reply. The PDF Extractor is the one exception:
its provider is scoped one level lower, inside the dashboard shell.

```mermaid
flowchart TB
  R["app/layout.js — RootLayout"] --> A
  A["SessionProvider (next-auth)"] --> B
  B["ThemeProvider (next-themes)"] --> C
  C["POTrackerProvider<br/>· sessionStorage cache keyed by email"] --> D
  D["ChatProvider<br/>· 5 channels: general/sap/summarize/document/myfiles<br/>· localStorage per channel per email<br/>· SSE reader + AbortController per channel"] --> E
  E["ProjectChatProvider<br/>· dynamic map keyed by projectId"] --> F
  F["ParquetConverterProvider<br/>· lazy DuckDB-WASM init (ensureEngine)<br/>· chunked upload state"] --> G
  G["app/dashboard/layout.js"] --> H
  H["ExtractionProvider<br/>(PDF Extractor only — scoped here, not root)"] --> I
  I["{page content}"]
```

---

## 6. File map — where each utility lives

`bff` = session-checked API route · `proxy` = rewritten straight to Python · `client` = runs
entirely in the browser with no network call.

### Shell, auth & shared plumbing

| File | Role | Kind |
|---|---|---|
| `app/layout.js` | Root HTML shell, mounts `Providers` | fe |
| `app/providers.js` | Every context provider: Session/Theme/PO Tracker/Chat/ProjectChat/ParquetConverter | fe |
| `app/page.js` | Landing page — sign in, register, video hero | fe |
| `app/forgot-password/page.js` | Password reset request form | fe |
| `app/reset-password/[token]/page.js` | Token-validated new-password form | fe |
| `app/api/auth/[...nextauth]/route.js` | NextAuth config — Credentials provider, JWT callbacks | bff |
| `middleware.js` | Edge RBAC gate for `/dashboard/sales` & `/api/sales` | bff |
| `next.config.mjs` | Rewrite table — direct proxy routes to `:8005` | — |
| `app/dashboard/layout.js` | Sidebar, header, greeting, utility nav, mounts `ExtractionProvider` | fe |
| `components/PageWrapper.js` | Fade-in transition wrapper used by every dashboard page | fe |
| `components/ui/button.jsx`, `input.jsx`, `label.jsx` | shadcn/radix form atoms | fe |
| `lib/utils.js` | `cn()` — clsx + tailwind-merge helper | — |
| `lib/backendAgent.js` | undici Agent with no header/body timeout, used by long-running SSE proxy routes | — |

### Per-utility files

| Utility | Frontend file(s) | Next API route(s) |
|---|---|---|
| AI Assistant (chat, all 5 modes) | `app/dashboard/_chat/ChatShell.js` (shared UI); `app/dashboard/page.js`, `sap-chat/page.js`, `write/page.js`, `docs-chat/page.js`, `files-chat/page.js` (one-line wrappers) | `app/api/assistant/stream`, `/chat-with-file`, `/models`, `/transcribe` |
| PDF / Invoice Extractor | `app/dashboard/invoice-extractor/page.js` (UI); `app/dashboard/ExtractionContext.js` (state/actions, background-safe) | none — direct proxy to `/pdf-extractor/*` |
| My Files hub | `app/dashboard/my-files/page.js` (MyFilesTab) | `app/api/filehub/list`, `/upload`, `/[id]`, `/query` |
| Projects hub + detail | `app/dashboard/my-files/page.js` (ProjectsTab); `app/dashboard/projects/page.js`, `projects/[id]/page.js` | `app/api/projects`, `/[id]`, `/[id]/chat`, `/[id]/upload`, `/[id]/history`, `/[id]/save-chat`, `/[id]/files/[fid]` |
| Parquet Converter | `app/dashboard/parquet-converter/page.js` (UI); `context.js` (DuckDB-WASM engine + chunk upload) | none — direct proxy to `/parquet/chunk`, `/parquet/convert` (only for files ≥10MB) |
| Inventory Hub / PO Tracker | `app/dashboard/po-tracker/page.js` (UI); `usePOTracker()` in `app/providers.js` (state/upload) | none — direct proxy to `/po-tracker/upload-report`; `app/api/po-tracker/brands` is the one BFF exception |
| Sales Intelligence | `app/dashboard/sales/page.js` | `app/api/sales/cells`, `/chat`, `/history` |
| Profile | `app/dashboard/profile/page.js` | none — reads fields already embedded in the NextAuth session |

---

## 7. Utility deep dives

### 7.1 AI Assistant — 5 chat channels

**Route:** `/dashboard` · `/sap-chat` · `/write` · `/docs-chat` · `/files-chat`

One shared engine (`ChatShell` + `ChatProvider`) powers five distinct "use cases": General,
SAP Data, Write/Summarize, Docs (file Q&A), and My Files (query an already-uploaded file).
Each keeps its own message history, streams independently, and survives navigation because
the state lives in the root-mounted `ChatProvider`, not the page.

- UI: `app/dashboard/_chat/ChatShell.js`
- State + network: `app/providers.js → ChatProvider`
- Voice input: `POST /api/assistant/transcribe`

```mermaid
sequenceDiagram
  participant U as User
  participant CS as ChatShell
  participant CP as ChatProvider.sendMessage
  participant N as Next API route
  participant P as Python /assistant/*
  participant L as Ollama model

  U->>CS: type message, hit Send
  CS->>CP: sendMessage({text, useCase, model, attachedFiles})
  alt myfiles channel OR files attached
    CP->>N: POST /api/assistant/chat-with-file (FormData)<br/>or /api/filehub/query (JSON)
    N->>P: forwarded + X-User-Email
    P-->>N: JSON {answer, rows, saved_file, next_actions}
    N-->>CP: JSON
  else general/sap/summarize/document text turn
    CP->>N: POST /api/assistant/stream (JSON)
    N->>P: POST /assistant/stream + X-User-Email
    P->>L: generate (model = qwen2.5:72b or mistral:7b)
    L-->>P: token stream
    P-->>N: text/event-stream: data:{t:"chunk"} ... data:{done:true, clean, next_actions, saved_file}
    N-->>CP: SSE passthrough
    CP->>CP: append tokens to last message live
  end
  CP-->>CS: message list updates, re-render
  CP->>CP: persist channel to localStorage (apex_chat_{channel}_{email})
```

### 7.2 Universal PDF / Invoice Extractor

**Route:** `/dashboard/invoice-extractor`

Turns any PDF into structured rows: pick a template (invoice, PO, resume, contract, receipt)
or describe fields in plain English, optionally let AI scan the PDF to suggest a schema, then
run extraction across every uploaded file. Runs via `ExtractionContext`, so it keeps
extracting in the background even if you switch to another dashboard tab.

- UI: `app/dashboard/invoice-extractor/page.js`
- State + network: `app/dashboard/ExtractionContext.js`

```mermaid
flowchart LR
  A["Pick template<br/>or type NL request<br/>or 'AI Suggest Fields'"] -->|"POST /pdf-extractor/parse-nl-fields<br/>or /suggest-fields"| B["Backend infers<br/>doc_fields + row_fields schema"]
  B --> C["Upload PDFs"]
  C -->|"POST /pdf-extractor/extract-custom<br/>per file, looped in ExtractionContext"| D["Backend parses PDF<br/>+ LLM extraction against schema"]
  D --> E["Rows streamed into UI live<br/>(visible from any dashboard page via header pill)"]
  E -->|"POST /pdf-extractor/download-excel-custom"| F["Backend builds .xlsx"]
  F --> G["Browser downloads blob"]
```

All of these are relative-path fetches (`/pdf-extractor/...`) → direct rewrite proxy, no
Next.js session check (§3-B).

### 7.3 My Files & Projects

**Route:** `/dashboard/my-files` · `/dashboard/projects/[id]`

Two tabs on one page. **My Files** is a flat personal file hub — upload anything, query it
from the "My Files" chat channel. **Projects** are named AI workspaces, each with its own
file set and its own persistent chat thread (`ProjectChatProvider`, keyed by project id).

- UI: `app/dashboard/my-files/page.js`, `app/dashboard/projects/page.js`, `projects/[id]/page.js`
- Project chat state: `app/providers.js → ProjectChatProvider`

```mermaid
flowchart TB
  subgraph MF["My Files"]
    U1["Upload (XHR, progress %)"] -->|"POST /api/filehub/upload"| N1["Next route: session check<br/>+ X-User-Email, streams body through"]
    N1 -->|"POST /filehub/upload"| P1["Backend stores file,<br/>auto-converts tabular → Parquet"]
    L1["List / Download / Delete"] -->|"/api/filehub/list · [id] · [id]/download"| P1
    Q1["'My Files' chat channel"] -->|"POST /api/filehub/query {file_id, input}"| P1
  end
  subgraph PJ["Projects"]
    C1["Create / list projects"] -->|"/api/projects"| P2["Backend project store"]
    O1["Open project"] -->|"/api/projects/[id]"| P2
    UP1["Upload file to project"] -->|"/api/projects/[id]/upload"| P2
    CH1["Project chat (SSE)"] -->|"/api/projects/[id]/chat"| P2
    H1["Chat history"] -->|"/api/projects/[id]/history"| P2
  end
```

### 7.4 Parquet Converter

**Route:** `/dashboard/parquet-converter`

The one utility that mostly *doesn't* call the backend. Files under 10 MB are parsed with
`xlsx` and converted to Parquet entirely inside a DuckDB-WASM instance running in a Web
Worker — schema edit, "Forge", view, and validate never leave the browser. Only files ≥10 MB
fall back to a chunked server upload.

- UI: `app/dashboard/parquet-converter/page.js`
- Engine + state: `app/dashboard/parquet-converter/context.js`
- WASM assets: `public/duckdb/*.wasm, *.worker.js`

```mermaid
flowchart TB
  A["Drop file"] --> B{"size ≥ 10MB?"}
  B -- "No — client path" --> C["FileReader + xlsx.js<br/>parses in-browser"]
  C --> D["Schema editor (rename / retype columns)"]
  D --> E["Forge: rows → TSV →<br/>DuckDB-WASM COPY TO PARQUET"]
  E --> F["Blob URL — download / open Viewer<br/>(paginated SQL) / Validate (SUMMARIZE)"]

  B -- "Yes — server path" --> G["Chunked upload, 700KB/chunk"]
  G -->|"POST /parquet/chunk × N"| H["Backend reassembles upload"]
  H -->|"POST /parquet/convert"| I["pandas + pyarrow conversion<br/>(per-sheet if multi-sheet)"]
  I --> F
```

Even server-converted files get loaded back into the same in-browser DuckDB engine for the
Viewer/Validate steps — the backend never re-serves query results, it only produces the
initial Parquet bytes.

### 7.5 Inventory Hub — PO Tracker

**Route:** `/dashboard/po-tracker`

Upload a brand's PO Excel report; the backend computes aging buckets, P1/P2 priority,
billing-readiness, and branch-transfer recommendations. State lives in `usePOTracker()` at
the app root and is cached to `sessionStorage` per logged-in email so it survives a page
refresh within the same session.

- UI: `app/dashboard/po-tracker/page.js`
- State + upload: `app/providers.js → POTrackerProvider`

```mermaid
sequenceDiagram
  participant U as User
  participant PT as POTrackerProvider
  participant R as rewrite proxy
  participant P as Python /po-tracker/*
  U->>PT: choose brand + upload Excel report
  PT->>R: POST /po-tracker/upload-report (FormData)
  R->>P: forwarded to :8005
  P-->>PT: JSON {summary, branch_transfer, top_p1, top_customers, aging_counts, ...}
  PT->>PT: cache to sessionStorage keyed by user email
  PT-->>U: KPI cards, bar charts, P1 table, branch summary render
```

### 7.6 Sales Intelligence

**Route:** `/dashboard/sales`

Live KPI dashboard sourced from SAP HANA — today/yesterday/YTD/QTD revenue, period
comparisons, top brands/customers/regions/products. Polls every 5 minutes. The only utility
gated by the edge `middleware.js` role check (§4) as well as normal session auth.

- UI: `app/dashboard/sales/page.js`
- Route protection: `middleware.js`

```mermaid
sequenceDiagram
  participant U as User
  participant MW as middleware.js
  participant N as /api/sales/cells
  participant P as Python /sales/*
  participant H as SAP HANA
  U->>MW: GET /dashboard/sales
  MW->>MW: role ∈ allowed sales roles?
  MW-->>U: allow or redirect ?access=denied
  loop every 5 min
    U->>N: GET /api/sales/cells
    N->>N: getServerSession() → role, brands, designation
    N->>P: GET /sales/cells + X-User-Role, X-User-Brands, X-User-Designation
    P->>H: live SQL query
    H-->>P: aggregates
    P-->>N: JSON KPI cells
    N-->>U: render KPI cards + ranked lists
  end
```

### 7.7 Profile

**Route:** `/dashboard/profile`

Pure read of the NextAuth session object — no backend call on render. Every field shown (SAP
ID, designation, branches, products, manager codes) was fetched once, at login, by
`/auth/employee-profile` and baked into the JWT (see §4). If HR data changes, the user must
sign out and back in to see it.

- UI: `app/dashboard/profile/page.js`

### 7.8 Auth pages

**Route:** `/` · `/forgot-password` · `/reset-password/[token]`

The odd one out: these three pages call the Python backend's *absolute* URL
(`NEXT_PUBLIC_BACKEND_URL`, client-side) directly from the browser — not through a Next API
route, not through the rewrite proxy. Sign-in is the exception, routed through NextAuth's
`signIn()` (§4). Registration is restricted to `@rptechindia.com` addresses, checked
client-side and (presumably) again on the backend.

- Landing / sign-in / register: `app/page.js` → `signIn()` (NextAuth) or `POST {BACKEND}/auth/signup/direct`
- Forgot password: `app/forgot-password/page.js` → `POST {BACKEND}/auth/forgot-password`
- Reset password: `app/reset-password/[token]/page.js` → `GET/POST {BACKEND}/auth/set-password/[token]`

---

## 8. Backend endpoint index

Every path the frontend calls on the Python backend, grouped by how it's reached.

### Via session-checked BFF routes (`app/api/**`)

| Next route | Backend path | Purpose |
|---|---|---|
| `/api/assistant/stream` | `POST /assistant/stream` | SSE token stream for general/sap/summarize/document chat |
| `/api/assistant/chat-with-file` | `POST /assistant/chat-with-file` | One-shot Q&A over an attached file |
| `/api/assistant/models` | `GET /assistant/models` | Which LLMs are loaded/available |
| `/api/assistant/transcribe` | `POST /assistant/transcribe` | Voice note → text |
| `/api/filehub/list, /upload, /[id], /query` | `/filehub/*` | Personal file hub CRUD + AI query |
| `/api/projects, /[id], /[id]/chat, /upload, /history, /save-chat, /files/[fid]` | `/projects/*` | Project workspaces, per-project chat & files |
| `/api/sales/cells, /chat, /history` | `/sales/*` | SAP HANA-backed KPIs and sales chat |
| `/api/po-tracker/brands` | `/po-tracker/brands` | Brand list for the upload dropdown (the one BFF call in an otherwise proxy-only utility) |

### Via direct rewrite proxy (`next.config.mjs`)

| Rewritten prefix | Used by |
|---|---|
| `/pdf-extractor/:path*` | Invoice/PDF Extractor — suggest-fields, parse-nl-fields, extract-custom, download-excel-custom |
| `/po-tracker/:path*` | PO Tracker — upload-report |
| `/parquet/:path*` | Parquet Converter — chunk, convert (large files only) |
| `/auth/:path*` | Landing/forgot/reset pages — but these actually call the absolute backend URL client-side, so this rewrite mostly guards against relative-path calls elsewhere |
| `/sales/:path*, /admin/:path*, /sap/:path*` | Reserved passthroughs — no current frontend caller found |
| `/api/:path*` (fallback only) | Catches anything not matched by a real `app/api/**` route — lowest priority so it never shadows the BFF routes above |

---

*APEX (RP Tech India) — frontend architecture reference.*
