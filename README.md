# Website Monitoring System

## User Guide & System Architecture

---

## 1. Application Overview

The Website Monitoring System automatically discovers pages within registered websites, captures their initial state, monitors their structure and content, detects meaningful changes, and generates screenshot evidence when changes are detected.

It helps users track website changes without manually checking every page. Each registered website has its own scan history, and every new successful scan is compared automatically with the latest successful scan for that website.

##  2. User Guide

### 2.1 Dashboard

The Dashboard provides an overview of the monitoring system, including:

- Registered websites
- Discovered and monitored pages
- Recent scan activity
- Detected changes
- Recent change summaries

### 2.2 Websites – Register Website

Use the Websites section to register and manage websites.

**To register a website:**

1. Open the Websites section.
2. Click **Register Website**.
3. Enter the website URL and required settings.
4. Submit the registration.
5. Start website discovery, or allow the configured registration workflow to initiate it.

The system discovers accessible internal pages under the registered website. Each discovered page is stored and tracked independently.

### 2.3 Website Selection and Previous Scan History

Select a registered website to view its previous scans.

Users can:

- Select a registered website.
- Automatically load scan history for the selected website.
- View scan number, date and time, status, monitored-page count and detected-change summary.
- Open a previous scan to inspect its summary and available evidence.
- Switch to another website and load that website's scan history.

Scan history is filtered by the selected website. Scans belonging to other websites are not displayed in the selected website's history.

### 2.4 Initial Base Scan

The first successful scan of a newly registered website becomes its **Base Scan (Initial Baseline)**.

The Base Scan records the initial state of the discovered pages. Since no earlier scan exists, the first scan is not treated as a change event.

### 2.5 Monitoring and Scan Now

The Monitoring area displays the selected website's monitored pages and scan activity.

Users can:

- View monitored pages.
- Check monitoring status and last checked time.
- Start a scan for the selected website using **Scan Now**, where available.
- Review the result after the scan completes.

The scheduler checks pages according to their configured monitoring intervals. A manually initiated scan follows the same capture and comparison workflow.

### 2.6 Scan History and Change Summary

The Scan History displays scans for the currently selected website.

Each scan can show:

- Scan number
- Scan date and time
- Status: Base Scan, Changed, No Changes or Failed
- Number of monitored pages
- Number of changed pages or detected changes
- Latest successful scan indicator

The newest scans are shown first. Selecting a scan opens its available summary and evidence.

**Automatic comparison sequence:**

- **Scan #1:** First successful scan; saved as the Base Scan.
- **Scan #2:** Compared against Scan #1.
- **Scan #3:** Compared against the immediately preceding successful scan.
- **Scan #4 and later:** Each scan is compared against the immediately preceding successful scan.

There is no need to select a comparison version manually.

### 2.7 Change Categories

The change summary groups detected changes into useful categories, where supported:

- **Text:** Added, removed or updated text.
- **HTML / DOM:** Added, removed or modified page elements and structure.
- **Image:** Changed image references or image content.
- **CSS / Visual:** Appearance changes such as background colour, styling, visibility or layout.

### 2.8 Evidence Viewer

The Evidence Viewer provides visual evidence for detected changes.

For a selected change event, users can compare:

- **Before:** Screenshot from the previous successful version.
- **After:** Screenshot from the current scan.
- **Difference:** Image highlighting visual regions that changed.

The evidence may also include changed-region information and visual difference measurements. Evidence is generated conditionally for detected changes, rather than for every unchanged monitoring cycle.

### 2.9 Settings and Clear Database

The Settings area provides system configuration and database management options, where available.

The **Clear Database** operation must:

- Display a confirmation warning before deletion.
- Require the user to explicitly confirm the operation.
- Clear monitoring records and associated evidence files as defined by the application.
- Preserve application source code, database schema and configuration.
- Return the application to an empty state ready for website registration.

---

## 3. System Architecture

The system follows this processing sequence:

1. Website Registration
|
2. Site Registry
|
3. Page Discovery / Playwright Crawler
|
4. Playwright + Chromium Rendering
|
5. Page Data Capture
|
6. DOM Normalization and Data Extraction
|
7. Structural, Style and Resource Fingerprint Generation
|
8. Initial Snapshot / Base Scan Storage
|
9. Scheduled or On-Demand Scan
|
10. Previous Successful Scan Matching
|
11. Structural, Content and Visual Change Detection
|
12. Change Summary and Event Generation
|
13. Conditional Screenshot Evidence Generation
|
14. Scan History, Evidence and Dashboard Display

### Architecture Components

| Component | Responsibility |
|---|---|
| Frontend | Provides website registration and selection, scan controls, scan history, change summaries and evidence viewing. |
| FastAPI Backend | Provides application APIs and coordinates registration, discovery, capture, monitoring and comparison. |
| Site Registry | Stores registered websites and their discovered pages. |
| Page Discovery / Crawler | Opens the registered website and discovers accessible internal links. |
| Playwright + Chromium | Loads and renders pages, including JavaScript-driven content, and provides page data and screenshots. |
| Page Data Extractor | Collects supported DOM/HTML, text, CSS/style, image and resource information. |
| DOM Normalizer | Reduces configured dynamic or irrelevant content before structural comparison. |
| Fingerprint Generator | Generates hashes or fingerprints for supported page structures, sections, styles and resources. |
| Snapshot Store | Stores page snapshots, scan metadata and baseline relationships. |
| Change Analyzer | Compares the current page capture with the corresponding previous successful capture. |
| Change Summary / Event Store | Stores detected differences and makes results available to the frontend. |
| Screenshot Evidence Engine | Generates before, after and difference screenshots for detected changes when evidence is required. |
| SQLite and File Storage | Store website, page, scan and event records, plus screenshot evidence files. |

### Render Deployment

The Render service is defined in `render.yaml` and uses the `backend` directory as its root. `PLAYWRIGHT_BROWSERS_PATH=/opt/render/project/src/.playwright-browsers` is configured for both build and runtime so Playwright installs and loads Chromium and Chrome Headless Shell inside the deployed application artifact instead of `/opt/render/.cache/ms-playwright`. The build command installs pinned Python dependencies from `requirements.txt` (`playwright==1.65.3`), installs Chromium with `python -m playwright install chromium` (without `--with-deps`), lists installed browsers, and runs `verify_playwright.py` to fail fast if headless Chromium cannot launch, render a test page, and close cleanly. At FastAPI startup, the backend verifies Playwright/Chromium paths and performs an actual headless launch against `https://example.com`. The start command runs one Uvicorn worker serving `app.main:app` on `$PORT`.

---

## 4. How the System Works

### 4.1 Website Registration and Discovery

1. The user registers a website URL.
2. The backend creates a website record.
3. The crawler opens the website using Playwright and Chromium.
4. It discovers accessible internal links.
5. Discovered pages are stored against the registered website.
6. Each discovered page becomes an independent monitoring target.

### 4.2 Initial Snapshot and Base Scan Creation

For each discovered page:

1. Playwright loads and renders the page.
2. The system captures the page DOM and supported page data.
3. Text, CSS/style, image and resource information is extracted.
4. The DOM is normalized according to the configured rules to reduce irrelevant dynamic differences.
5. Structural and resource fingerprints are generated.
6. The initial page snapshot is stored with its scan and website references.
7. The first successful scan is marked as the website's Base Scan.

The first scan is the initial reference state. No change event or before/after comparison is generated for that initial scan because no previous version exists.

### 4.3 Scheduled and On-Demand Monitoring

1. The scheduler selects pages due for monitoring, or the user starts a scan manually.
2. Playwright revisits each monitored page.
3. The current page state is captured and processed using the same extraction workflow.
4. The system associates the current capture with the correct website and page.
5. The current capture is compared with the latest successful scan for that website.

Monitoring intervals are configurable. Each discovered page is tracked independently.

### 4.4 How Previous Scans Are Matched

When a user selects a registered website, the frontend requests scan history for that website. The backend retrieves the corresponding records using the website identifier.

For comparison, the system:

- Matches the current capture to the same monitored page.
- Retrieves the corresponding page state from the latest successful comparison scan.
- Compares the current page state with that previous page state.
- Keeps the original Base Scan identifiable in scan history.

The comparison is automatic. Users do not need to choose a **Compare Against** version.

### 4.5 Structural and Content Comparison

The system compares the latest page state against the previous successful page state using supported signals:

- **Hash / fingerprint comparison:** Identifies changes in page elements, sections and page-level structure.
- **Text comparison:** Identifies added, removed or updated text.
- **DOM / HTML comparison:** Identifies changes in elements and page structure.
- **Style comparison:** Identifies supported CSS and visual-style changes, including background-colour changes.
- **Image / resource comparison:** Identifies changed image references or monitored resources.
- **Layout comparison:** Identifies changes in element position, dimensions and visibility where layout data is captured.

### 4.6 Visual Comparison

Structural comparison alone may not identify every appearance-only change. The visual comparison workflow evaluates the previous and current screenshots when suitable evidence is available.

The visual analysis can use:

- **Image alignment:** Helps account for small shifts between screenshots.
- **SSIM:** Measures similarity between image regions or screenshots.
- **OpenCV image differencing:** Identifies pixels or regions that differ.
- **Changed-region analysis:** Helps locate and outline areas of visual difference.

This provides an additional way to identify visual changes such as background-colour, image, styling or layout changes that may not produce a text change.

### 4.7 Change Detection and Event Generation

When meaningful changes are detected:

1. Changed page elements, content or visual regions are identified.
2. Differences are grouped into supported categories such as text, HTML/DOM, image and CSS/visual.
3. A change summary or event record is generated.
4. The result is stored and associated with the website, page and scan.
5. Screenshot evidence generation begins when required.
6. The frontend displays the result in scan history and the change summary.

### 4.8 Screenshot Evidence Generation

For a confirmed change where visual evidence is required, the system can generate:

| Evidence | Description |
|---|---|
| Before Screenshot | Visual state from the previous successful capture. |
| After Screenshot | Current visual state from the new scan. |
| Difference Screenshot | Image highlighting visual differences between the two captures. |

The system can also store changed-region information and visual difference measurements.

Screenshot evidence is generated conditionally rather than on every monitoring cycle. If a valid previous screenshot is unavailable, the evidence should indicate that the before image is missing rather than presenting an incomplete comparison as complete.

### 4.9 When No Change Is Detected

If the current page state matches the previous successful state across the enabled comparison signals:

1. The system compares the available page fingerprints and extracted data.
2. It checks the supported content, structure, style, resource and layout signals.
3. No meaningful change event is generated for the unchanged page.
4. Change-specific screenshot evidence is not generated.
5. No difference image is created.
6. The existing successful baseline remains the comparison reference.
7. Duplicate snapshot storage can be skipped when the configured unchanged-state rules allow it.
8. Monitoring continues in the next scheduled cycle.

**Example:**

| Check | Previous Snapshot | Current Snapshot |
|---|---|---|
| Page Fingerprint | A8F91C | A8F91C |
| Structural Changes | None | None |
| Text Changes | None | None |
| Style / Resource Changes | None | None |
| Layout Changes | None | None |
| Change Event | — | Not generated |
| Change Evidence | — | Not generated |

**Result: No Change Detected**

This approach avoids unnecessary change events and evidence captures.

**Important:** An identical structural hash alone does not guarantee an identical rendered appearance. CSS-only, image-only or other visual changes require the relevant style, resource or visual comparison signals to be checked.

### 4.10 Next Monitoring Cycle and Baseline Update

After a scan is processed:

- The first successful scan remains recorded as the original Base Scan.
- A later successful scan is compared against the immediately preceding successful scan.
- After a successful comparison, the new successful scan becomes the active baseline for the next scan.
- If no change is detected, the current successful state remains equivalent to the previous baseline; duplicate snapshot storage may be skipped according to the configured storage rules.
- A failed or incomplete scan must not replace the latest successful baseline.
- The scheduler continues monitoring according to the configured interval.

---

## 5. Data Storage

The system uses SQLite databases and file storage for persistent monitoring data.

| Data | Purpose |
|---|---|
| Registered Websites | Stores website registration details. |
| Discovered Pages / Monitoring Targets | Stores discovered internal pages and their website association. |
| Scan History | Stores scan timestamps, statuses, sequence information and comparison relationships. |
| Page Snapshots | Stores processed page data, structure and fingerprints. |
| Baseline References | Identifies the initial Base Scan and the latest successful comparison baseline. |
| Change Events / Summaries | Stores detected changes and their classifications. |
| Change Evidence | Stores screenshot evidence metadata and file locations. |

The monitoring database and browser capture database remain separate where the existing application architecture uses separate databases.

---

## 6. Important System Behaviour

- Every discovered page is tracked independently.
- Selecting a website loads only that website's previous scan history.
- The first successful scan becomes the initial Base Scan.
- Every subsequent scan is compared automatically with the immediately preceding successful scan.
- The original Base Scan remains identifiable in scan history.
- Failed or incomplete scans do not replace the latest successful baseline.
- Text, HTML/DOM, CSS/style, image/resource and visual signals contribute to change detection where supported.
- Background-colour and other appearance-only changes require style or visual comparison signals, not only structural hashes.
- Unchanged pages do not generate change events or change-specific screenshot evidence.
- Screenshot evidence is generated conditionally for detected changes.
- Previous scan records remain available for historical review.
- Monitoring continues through scheduled or user-initiated scans.
- Journey Automation functionality is currently disabled.

---

## 7. Project Purpose

The system provides automated website registration, internal page discovery, continuous monitoring, sequential baseline comparison, meaningful change detection and visual screenshot evidence.

Its main objective is to identify what changed, which page was affected, and how the page looks before and after the change. It maintains website-specific scan history and uses the latest successful scan for automatic comparison while avoiding unnecessary change events and screenshot evidence.