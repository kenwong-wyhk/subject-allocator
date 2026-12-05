# Firebase Student Portal Setup Guide (Option A — Zero Exam Marks Online)

This guide walks you through deploying the split-architecture Student Portal on **Google Firebase's free Spark plan** (no credit card required for normal secondary school cohort volume) and syncing it with your local **Subject Allocator** desktop web app.

---

## Architecture & Privacy Guarantee ("Zero Exam Marks Online")

| Data Category | Stored on Firebase? | Stored on Teacher's Mac? |
| --- | --- | --- |
| Master Marksheet raw scores & component marks | **NO — Blocked by firewall** | Yes (local only) |
| Average Score, subject merit ranks, subject cut-offs | **NO — Blocked by firewall** | Yes (local only) |
| Justified-envy audit details & repeater flags/tiers | **NO — Blocked by firewall** | Yes (local only) |
| Full cohort assignment tables & swap-chain partner names | **NO — Blocked by firewall** | Yes (local only) |
| Student identity roster (`studentId`, `class`, `num`, `name`, `chiName`, `email`) | Yes (`/students/{studentId}`) — own-doc read only | Yes |
| Student Stage 1 preference ranking (`1..M`) + Math/External selections | Yes (`/submissions/{studentId}`) — own-doc read/write | Pulled locally + CSV backup |
| Individual stripped timetable (`{block, subject, isExternal}`) | Yes (`/results/{studentId}`) — own-doc read only | Generated locally by MILP |
| Student Stage 2 Drop/Add request (`override` strictly forbidden) | Yes (`/appeals/{studentId}`) — own-doc read/write | Pulled locally (`override=auto`) |
| Append-only submission/withdrawal timestamps | Yes (`/auditLogs/{logId}`) — teacher-read, no edit/delete | Viewable in Teacher tab |

All optimization (Stage 1 exact MILP & Mode 2 Deferred Acceptance, plus Stage 2 Appeal MILP) runs **100% locally** inside Subject Allocator on your Mac.

---

## Step 0: Preview Offline First (No Firebase Account Needed)

Before creating a Firebase project, you can test every student stage on your Mac:

1. Start Subject Allocator (double-click **`Start Subject Allocator.command`** on macOS, **`Start Subject Allocator.bat`** on Windows, or run `python3 app.py --port 8765`).
2. Click the **`Student Portal · Firebase Sync`** tab in the top navigation bar (target defaults to **Local simulator**).
3. Click **`Open Local Student Portal Preview`** (`/student`) to test:
   - `Stage 1 Open`: rank subjects with Up/Down arrows or auto-swapping dropdowns, confirm parent/guardian discussion and agreement, and save choices.
   - `Round 1 Published`: inspect individual `X1 / X2 / X3` timetable tiles.
   - `Stage 2 Appeals Open`: submit, edit, or withdraw a Drop/Add appeal.
   - `Final Published`: inspect updated blocks and sanitized appeal outcomes.
   - `Closed`: confirm read-only closed state.

---

## Step 1: Create a Free Firebase Project (Spark Plan)

1. Go to [https://console.firebase.google.com/](https://console.firebase.google.com/) and sign in with your Google account (`kenwong@wahyan.edu.hk`).
2. Click **Add project** (e.g., `wyhk-electives-2026`).
3. Keep the **Spark (free)** plan. You can disable Google Analytics (not needed and minimizes tracking).
4. Wait ~20 seconds for the project to be created.

---

## Step 2: Enable Cloud Firestore

1. In the left sidebar, go to **Build → Firestore Database** → **Create database**.
2. Choose **Standard edition** and pick the region closest to Hong Kong: **`asia-east2` (Hong Kong)** (or `asia-east1`).
3. Start in **Production mode** (we will deploy our strict zero-trust rules from `firebase/firestore.rules` in Step 5).
4. Click **Create**.

---

## Step 3: Enable Google Sign-In & Restrict Authorized Domains

1. In the left sidebar, go to **Build → Authentication** → **Get started**.
2. Open **Sign-in method** → click **Google** → toggle **Enable**.
3. Set the support email to your school email (`kenwong@wahyan.edu.hk`) and click **Save**.
4. Open **Settings → Authorized domains** and verify that:
   - `<your-project-id>.web.app`
   - `<your-project-id>.firebaseapp.com`
   - `localhost` and `127.0.0.1` (required so the local Teacher app on your Mac can run Google Sign-In popup!)
   are listed. Add `127.0.0.1` if it is not already present.

> **Why no service-account JSON key?**  
> Subject Allocator uses **Firebase Auth Google Sign-In** directly in your browser. It sends a fresh, short-lived Google ID token to Cloud Firestore REST API per sync call, verified against `isTeacher()` in `firestore.rules`. No long-lived private key file ever sits on disk.

> **Google Workspace domain security:**  
> `firestore.rules` enforces `request.auth.token.email_verified == true` and `@wahyan.edu.hk` domain matching on the server side, AND binds every document read/write to `request.auth.token.email`. Even if a user modifies `studentId` in browser DevTools, Firestore rejects the request with `PERMISSION_DENIED`.

---

## Step 4: Register a Web App & Copy `firebaseConfig`

1. Click the **Gear icon → Project settings** → scroll down to **Your apps**.
2. Click the Web icon (**`</>`**), name it `Student Portal`, and check **Also set up Firebase Hosting**.
3. Copy the `firebaseConfig` object shown by Firebase Console:
   ```json
   {
     "apiKey": "...",
     "authDomain": "your-project-id.firebaseapp.com",
     "projectId": "your-project-id",
     "storageBucket": "your-project-id.firebasestorage.app",
     "messagingSenderId": "000000000000",
     "appId": "1:000000000000:web:..."
   }
   ```
4. Open Subject Allocator → **`Student Portal · Firebase Sync`** tab:
   - Paste `firebaseConfig` into the config box (raw JS snippet or JSON both work).
   - Verify **School email domain** (`wahyan.edu.hk`) and **Teacher admin emails** (`kenwong@wahyan.edu.hk`, plus any co-teachers separated by commas).
   - Leave **"Also write gitignored `firebase/public/firebase-config.js` & `firebase/.firebaserc`"** checked.
   - Click **`Save local config`**.

> Both `.portal_config.json`, `firebase/public/firebase-config.js`, and `firebase/.firebaserc` are listed in `.gitignore` so your project ID and config are never committed to Git.

---

## Step 5: Deploy Firestore Rules, Indexes & Hosting

Requires **Node.js LTS** (`https://nodejs.org/`) once on the computer you deploy from for `npx firebase-tools` (not needed for daily local allocation or syncing).

### Option A — Double-Click Script (macOS / Windows)
- **macOS:** Double-click **`Deploy Firebase Portal.command`** in the repository root (or `firebase/deploy_firebase.command`).
- **Windows:** Double-click **`Deploy Firebase Portal.bat`** in the repository root (or `firebase/deploy_firebase.bat`).

Both scripts will:
1. Verify (or auto-generate from `.portal_config.json` via `firebase/sync_hosting_config.py`) `firebase/public/firebase-config.js` and `firebase/.firebaserc`.
2. Prompt you to sign in to Firebase CLI (`firebase login`) on first run.
3. Deploy `firestore.rules`, `firestore.indexes.json`, and `firebase/public/` Hosting.

### Option B — Terminal Command
```bash
cd firebase
npx --yes firebase-tools login
npx --yes firebase-tools deploy --only firestore:rules,firestore:indexes,hosting
```

Your Student Portal is now live at:
```
https://<your-project-id>.web.app
```

---

## Step 6: Annual School Workflow (Stage 1 → Stage 2)

1. **Before Stage 1 Opens**:
   - Load your F3 roster (with optional email column; otherwise defaults to `s<studentId>@wahyan.edu.hk`) in Stage 1, and mark any F3 repeaters / leaving students as **Excluded** so they are skipped.
   - Open **`Student Portal · Firebase Sync`** → click **`Sign in with Google (@wahyan.edu.hk)`** → target switches automatically to **Live Firebase**.
   - Set **Active portal stage** to **`Stage 1 Open (Preferences)`**, set **Stage 1 deadline**, **Offered subjects**, and optional **Announcement**.
   - Click **`Push Roster & Config`**.
   - Share `https://<your-project-id>.web.app` with students.

2. **Monitor Submissions Live**:
   - Click **`Refresh live progress`** to check per-class completion (`3W 35/35`, etc.) and use **`Copy missing emails`** to remind pending students.

3. **Close Stage 1 & Run Local Optimization**:
   - Switch **Active portal stage** to **`Closed`** → click **`Update stage & config`**.
   - Click **`Pull Stage 1 Submissions → Optimizer`** (automatically saves a timestamped UTF-8 BOM backup CSV to gitignored `portal_backups/` and loads the cohort into Stage 1).
   - In **Stage 1**, attach your local **Master Marksheet** (stays 100% on your Mac!), configure blocks/caps/F4 repeaters, and click **Run exact optimization**.

4. **Publish Round 1 Results**:
   - In **`Student Portal · Firebase Sync`**, choose the finalized scenario in **Publish Round 1 Results** and click **`Publish Round 1 Results → Portal`** (automatically flips stage to `round1_published` if checked).

5. **Open Stage 2 Drop/Add Appeals**:
   - Set **Active portal stage** to **`Stage 2 Appeals Open`**, set **Stage 2 deadline**, and click **`Update stage & config`**.
   - When the appeal window closes, set stage back to **`Round 1 Published`** (read-only) or **`Closed`**.
   - Carry your published scenario into **Stage 2** (or reload its saved Excel workbook).
   - Click **`Pull Stage 2 Appeals → Queue`** (validates every request against Round 1 and forces `override = auto`).
   - Run **Stage 2 appeal optimization** locally (applying any teacher `Force Approve` / `Force Reject` overrides locally as needed).

6. **Publish Final Results**:
   - Click **`Publish Final Results → Portal`** (flips stage to `final_published` if checked). Every student sees only their own final `X1..XK` timetable blocks and a sanitized appeal status/explanation (no classmate swap names, no merit ranks, no cut-offs).

---

## Transfer to Another Mac or Windows PC

1. **Get the repository files**:
   - **Option 1 (Git):** `git clone https://github.com/kenwong-wyhk/subject-allocator.git`
   - **Option 2 (Portable archive):** Extract `Subject-Allocator-Portable.zip`.
2. **Launch Subject Allocator**:
   - Double-click **`Start Subject Allocator.command`** (macOS) or **`Start Subject Allocator.bat`** (Windows; requires Python 3.10+ from [python.org/downloads](https://www.python.org/downloads/) with **"Add python.exe to PATH"** checked).
3. **Reconnect your Firebase project**:
   - Copy your existing gitignored `.portal_config.json` into the project root folder, **or** paste and save `firebaseConfig` once in **`Student portal → Firebase configuration`**.
4. **Redeploy Hosting / Firestore rules (optional)**:
   - Double-click **`Deploy Firebase Portal.command`** (macOS) or **`Deploy Firebase Portal.bat`** (Windows). **Node.js LTS** (`https://nodejs.org/`) is required only when redeploying Firebase Hosting or security rules.

---

## Troubleshooting

- **`auth/unauthorized-domain` during Teacher Sign-In**: Add `127.0.0.1` and `localhost` under Firebase Console → Authentication → Settings → Authorized domains.
- **`PERMISSION_DENIED` on Teacher sync**: Confirm you are signed in with `kenwong@wahyan.edu.hk` (bootstrap admin in `firebase/firestore.rules`) or an email listed in `/config/admins.emails`, and that Firestore rules have been deployed (`firebase deploy --only firestore:rules`).
- **Student email is not `s{studentId}@wahyan.edu.hk`**: Make sure the student's actual `@wahyan.edu.hk` email is in the pushed roster. After signing in with Google, the portal prompts them for their Student ID and verifies it strictly against `/students/{studentId}.email`.
- **Expired Firebase ID token**: Google ID tokens expire after 1 hour. Sign out and sign in again (or let the Firebase SDK refresh automatically) before clicking sync.
- **Updating bootstrap admin email**: Edit `'kenwong@wahyan.edu.hk'` in `firebase/firestore.rules` (and `DEFAULT_BOOTSTRAP_ADMIN` in `allocator/firebase_sync.py` if changing permanently), then redeploy rules.
