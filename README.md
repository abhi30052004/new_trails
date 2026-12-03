# Website Monitoring System
## User Guide & System Architecture

---

## 1. Application Overview

The Website Monitoring System automatically discovers website pages, monitors their structure and content, detects meaningful changes, and captures screenshot evidence.

It helps users track website changes without manually checking every page.

## 2. User Guide

### 2.1 Dashboard
The Dashboard provides an overview of the monitoring system, including:
- Registered websites
- Discovered pages
- Active monitoring targets
- Detected change events
- Recent monitoring activity

### 2.2 Websites
Use the Websites section to register and manage websites.

**To register a website:**
1. Open the Websites section.
2. Click **Register Website**.
3. Enter the website URL and required settings.
4. Submit the registration.
5. Start website discovery.

The system automatically discovers accessible internal pages.

### 2.3 Discovered Pages
View all pages discovered under registered websites.

Users can:
- View discovered pages.
- Inspect individual page details.
- Check discovery status.
- Capture a snapshot when required.

Each discovered page is tracked independently.

### 2.4 Monitoring
The Monitoring section displays registered pages and their monitoring status.

Users can:
- View monitoring targets.
- Check configured monitoring intervals.
- View the last checked time.
- Monitor page-check activity.

The scheduler automatically checks pages according to their configured intervals.

### 2.5 Change Events
The Change Events section displays meaningful changes detected by the system.

Users can:
- View detected events.
- Filter events by website, page, severity, or status.
- Open an event to inspect its details.
- Update event status.

### 2.6 Evidence Viewer
The Evidence Viewer provides visual evidence for detected changes.

For a selected event, users can compare:
- **Before:** Previous page screenshot.
- **After:** Current page screenshot.
- **Difference:** Image highlighting changed regions.

Users can inspect changed areas and the visual difference percentage.

### 2.7 Snapshot Explorer
The Snapshot Explorer provides access to stored page snapshots.

Users can:
- View snapshot history.
- Inspect extracted components.
- Explore structured entities.
- View element, section, and page hashes.

### 2.8 Settings
The Settings section provides system configuration and database management options.

Operations such as clearing database records or deleting websites should require confirmation.

---

## 3. System Architecture

The system follows this processing sequence:

<escape>1. Scheduler
       |
2. Site Registry
       |
3. Playwright Crawler
       |
4. DOM Normalizer
       |
5. Component Extractor
       |
6. Structured Extractor
       |
7. Layout Extractor
       |
8. Merkle Tree Builder
       |
9. Snapshot Store
       |
10. Next Crawl
       |
11. Change Detection
       |
12. Event Generator
       |
13. Screenshot Evidence Engine
       |
14. Event, Evidence & Dashboard Storage</escape>

### Architecture Components

| Component | Responsibility |
|---|---|
| Scheduler | Runs monitoring tasks at configured intervals. |
| Site Registry | Stores registered websites and their discovered pages. |
| Playwright Crawler | Opens websites, renders JavaScript and discovers internal links. |
| DOM Normalizer | Removes dynamic and irrelevant content before comparison. |
| Component Extractor | Identifies headers, navigation, sidebars, banners, product grids, filters, pagination and footers. |
| Structured Extractor | Extracts products, prices, buttons, tabs, forms and other entities. |
| Layout Extractor | Captures element positions, dimensions and visibility. |
| Merkle Tree Builder | Generates element, section and page hashes. |
| Snapshot Store | Stores processed page snapshots and metadata. |
| Change Detection | Compares previous and current page states. |
| Event Generator | Creates events for meaningful changes. |
| Screenshot Evidence Engine | Captures before, after and difference screenshots for confirmed changes. |
| Dashboard | Displays websites, pages, monitoring activity, events and evidence. |

---

## 4. How the System Works

### 4.1 Website Registration and Discovery

1. The user registers a website.
2. The crawler opens the website using Playwright and Chromium.
3. It discovers accessible internal links.
4. Discovered pages are stored in the Site Registry.
5. Each page becomes an independent monitoring target.

### 4.2 Initial Snapshot Creation

For each discovered page:

1. Playwright loads and renders the page.
2. The system captures the page DOM.
3. The DOM is normalized to remove unnecessary dynamic content.
4. Components and structured entities are extracted.
5. Layout information is collected.
6. Element, section and page hashes are generated.
7. The processed snapshot is stored in SQLite as the initial baseline.

### 4.3 Scheduled Monitoring

1. The scheduler selects pages due for monitoring.
2. Playwright revisits each page.
3. The latest page state is captured and processed.
4. The system compares it with the previous successful snapshot.

Monitoring intervals are configurable. Each page is tracked independently.

### 4.4 Structural Comparison

The system compares the latest page state against its previous snapshot using:

- **Hash comparison:** Identifies changes in elements, sections and pages.
- **Entity comparison:** Identifies added, removed or modified content.
- **Layout comparison:** Identifies changes in element position, dimensions and visibility.

### 4.5 Change Detection and Event Generation

When meaningful changes are detected:

1. Changed elements and sections are identified.
2. Changes are classified by severity.
3. A change event is generated.
4. The event is stored in the database.
5. Screenshot evidence generation begins.

### 4.6 Screenshot Evidence Generation

For a confirmed change, the system generates:

| Evidence | Description |
|---|---|
| Before Screenshot | Visual state from the previous snapshot. |
| After Screenshot | Current visual state of the page. |
| Difference Screenshot | Highlights the visual differences. |

The system also records changed regions and visual difference information.

Screenshot evidence is generated conditionally, rather than on every monitoring cycle.

### 4.7 When No Change Is Detected

If the current page state matches the previous successful snapshot:

1. The system compares the generated hashes.
2. It checks structured entities and layout information.
3. No meaningful change event is generated.
4. No screenshot evidence is generated.
5. No difference image is created.
6. The previous successful snapshot remains the baseline.
7. A duplicate snapshot is skipped when the page hash is unchanged.
8. Monitoring continues in the next scheduled cycle.

**Example:**

| Check | Previous Snapshot | Current Snapshot |
|---|---|---|
| Page Hash | A8F91C | A8F91C |
| Structural Changes | None | None |
| Entity Changes | None | None |
| Layout Changes | None | None |
| Change Event | — | Not generated |
| Screenshot Evidence | — | Not generated |

**Result: No Change Detected**

This approach avoids unnecessary screenshots, duplicate snapshots and change events.

**Important:** Identical structural hashes do not guarantee identical visual appearance. CSS-only, image-only or other visual changes may require lightweight visual validation to detect them.

### 4.8 Next Monitoring Cycle

After processing a page:
- If a change is successfully processed, the new successful snapshot becomes the reference for the next comparison.
- If no change is detected, the previous successful baseline remains unchanged.
- The scheduler continues monitoring according to the configured interval.

---

## 5. Data Storage

The system uses SQLite databases for persistent storage.

| Data | Purpose |
|---|---|
| Registered Websites | Stores website registration details. |
| Discovered Pages | Stores discovered internal pages. |
| Page Snapshots | Stores processed page structure and hashes. |
| Change Events | Stores detected changes and their severity. |
| Change Evidence | Stores screenshot evidence metadata and file locations. |

The monitoring database and browser capture database remain separate.

---

## 6. Important System Behaviour

- Every discovered page is monitored independently.
- Internal website discovery identifies accessible pages within the registered website.
- Dynamic and irrelevant DOM content is normalized before comparison.
- Monitoring intervals are configurable.
- Unchanged pages do not generate change events or screenshot evidence.
- Duplicate snapshots are skipped when the page hash remains unchanged.
- Screenshot evidence is generated only for confirmed meaningful changes.
- Previous successful snapshots are retained as comparison baselines.
- Monitoring continues automatically through scheduled cycles.
- Journey functionality is currently disabled.

---

## 7. Project Purpose

The system provides automated website discovery, continuous page monitoring, structural change detection and visual screenshot evidence.

Its main objective is to identify meaningful website changes, show exactly where they occurred, and maintain a history of those changes while avoiding unnecessary snapshots and screenshots.