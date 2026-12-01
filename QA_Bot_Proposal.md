# QA Bot

---

## 1. Proposed Project

QA Bot is a modular, AI-assisted computer automation and UI testing platform that operates native desktop applications and browser-based applications through a unified automation interface. Its primary user experience is a CLI operated through PowerShell or another terminal. Users enter a website URL and select **Autonomous Scan** to discover pages and generate tests, or **Task-Guided Testing** to describe a goal and have the agent execute and verify the requested workflow. Users can also execute recorded workflows or invoke automation through an SDK, REST API or MCP server.

QA Bot combines desktop accessibility automation, a self-developed browser automation engine based on Chrome DevTools Protocol (CDP), screenshot/vision-based interaction, OCR, keyboard/mouse input, verification, bounded recovery, execution evidence and reporting. Chromium runs in visible/headed mode by default, so users can watch browser activity while live logs and progress appear in the terminal.

QA Bot is intended to be reusable: its automation core can be integrated into other applications so their services, jobs, workflows or user interfaces can trigger approved automation and receive structured execution results.
## 2. Objectives

- Automate native Windows applications and Chromium-based browser applications.
- Build browser automation directly on CDP without Playwright or Selenium.
- Provide AI-assisted task interpretation and action planning using configurable LLMs via OpenRouter.
- Combine semantic/accessibility, DOM, visual, OCR and coordinate interaction methods.
- Verify actions rather than assuming they succeeded.
- Detect, classify, record and report failures with evidence.
- Offer bounded recovery and replanning.
- Expose automation capabilities through an SDK, REST API and MCP server.
- Provide reusable workflow recording and replay.
- Provide a CLI for scan setup, live run monitoring, results, configuration and report access.
- Implement safety policies and human approval for consequential actions.

## 3. Core Features

### 3.1 Hybrid Automation Engine
QA Bot will select the most suitable interaction method for each target:
1. Browser DOM/semantic targeting through our CDP-based browser engine.
2. Windows UI Automation/accessibility targeting for native controls.
3. OCR and computer vision for visually rendered or poorly exposed controls.
4. Coordinate-based mouse and keyboard interaction as a fallback.

The system will use an engine routing layer with common action and observation contracts.

### 3.2 Native Desktop Automation
- Launch and identify applications.
- Discover and inspect windows.
- Capture screen and window screenshots.
- Inspect accessibility trees and control properties.
- Click, double-click, right-click and move the pointer.
- Type text and send keyboard keys/shortcuts.
- Drag and drop where supported.
- Scroll vertically and horizontally, including targeted scrolling.
- Read control states where accessible.
- Verify changes and record action results.

**Proposed Windows implementation:** Python with pywinauto/UI Automation, Windows APIs as required, and a limited input fallback such as PyAutoGUI. Windows UI Automation and accessibility mechanisms will be preferred where they provide reliable control targeting.

### 3.3 Own Browser Automation Engine (No Playwright or Selenium)
QA Bot will implement its own browser engine using direct Chrome DevTools Protocol (CDP) communication over WebSocket for initial Chromium support (Chrome/Edge). Browser sessions will run in visible, headed mode by default so users can watch the browser open, navigate, click, scroll, fill forms and execute tests in real time.

Planned browser capabilities:
- Browser and page session management.
- Discover browser targets, tabs and frames.
- Navigation and page lifecycle observation.
- DOM inspection and DOM snapshots.
- Find elements using text, roles, attributes and selector strategies.
- Click and other pointer interactions.
- Input filling and keyboard events.
- Hover, drag and scrolling.
- Wait for targets and page conditions.
- Screenshot capture during page loading, before or after important actions, on failures, and at final states.
- Dialog and frame handling, as feasible.
- Downloads and browser event monitoring, as feasible.
- Element visibility, enabled state and bounding-box inspection.
- Action and page-state verification.

CDP communicates with the browser through protocol commands/events. The team will implement the relevant protocol operations and abstractions; this is not a wrapper around Playwright or Selenium. Neither Playwright nor Selenium will be used.

**Initial scope:** Chromium-based browsers. Firefox and Safari are out of initial scope.

### 3.4 Perception and Visual Interaction
- Full-screen, window and region screenshot capture.
- OCR for visible text and error messages.
- Image/region matching and visual target grounding.
- Vision-model screenshot interpretation when necessary.
- Bounding-box calculation and coordinate mapping.
- DPI/resolution and screenshot scaling handling.
- Coordinate validation against current screen bounds.
- Fresh screenshot capture before coordinate-sensitive actions.

OCR and vision are fallback/assistive methods rather than the sole interaction method.

### 3.5 Scrolling and Input Handling
- Target-aware scroll operations.
- Controlled scroll increments.
- Scroll-to-element for browser targets.
- Scroll inside detected/selected containers where possible.
- Scroll up/down/left/right.
- Keyboard navigation.
- Pointer position and screen-bound validation.
- Verification that the target region/state changed after scrolling.
- Support for multiple screen resolutions and DPI scaling, subject to testing.

### 3.6 AI Agent and Orchestrator
- Natural-language task interpretation.
- Task decomposition into steps.
- Structured action proposals.
- Tool selection and engine routing.
- Observe–plan–act–verify loop.
- Context management across steps.
- Configurable LLM provider/model through OpenRouter.
- Vision-capable model support where needed.
- Structured output validation.
- Action allowlists and policy checks.
- Maximum step/time limits.
- Run cancellation.
- Completion determination based on recorded evidence.

The LLM will propose and reason about actions; the execution system will validate and perform them. Deterministic verification and records will not depend solely on the model's narrative.

### 3.7 Verification Engine
QA Bot will provide verification mechanisms based on:
- Browser DOM and page state.
- Native accessibility/control state.
- OCR text.
- Screenshot or visual comparison.
- Application/window/process state where appropriate.
- File existence or other permitted local evidence for selected workflows.

Verification outcomes will be represented as **verified, failed, uncertain, or not verified**, rather than treating every action as successful.

### 3.8 Failure Detection and Recovery
Failure categories may include:
- Target not found.
- Target not visible or disabled.
- Click/input not delivered or not verified.
- Unexpected state/window.
- Timeout.
- Navigation or application error.
- Browser/desktop engine failure.
- OCR/visual uncertainty.
- Verification failure.
- LLM/API failure.
- Permission or safety-policy refusal.

Recovery may include refreshing observations, reacquiring a target, choosing another interaction method, bounded retry, or safe replanning. Consequential actions will not be automatically repeated unless the system can establish that repetition is safe.

Recovery attempts will be capped. Unrecoverable or unsafe failures will stop the run or require human intervention.

### 3.9 Evidence and Reporting
Each run and step can record:
- Run and step IDs.
- Task and action description.
- Engine and method used.
- Target information.
- Start/end timestamps and duration.
- Expected and observed result.
- Verification method and outcome.
- Status and error classification.
- Retry/recovery history.
- Screenshot/evidence references, including captures of page loading, important actions, failures and final states.
- Relevant logs and sanitized model/tool metadata.

Reports:
- HTML report.
- JSON report.
- Optional CSV export.
- Screenshots saved locally and embedded or linked in HTML and JSON reports.
- Execution timeline.
- Summary metrics.
- Failure details and suggested diagnostic information.

### 3.10 CLI Experience
The command-line interface is the primary user experience and runs in PowerShell or another terminal. Users can enter a website URL, select an execution mode and inspect run output without a separate graphical user interface.

Supported CLI workflows:
- **Autonomous Scan:** provide a URL and scan limits; QA Bot discovers reachable pages, records page structure, identifies candidate flows and generates and executes relevant tests within configured boundaries.
- **Task-Guided Testing:** provide a URL and a natural-language goal or test instructions; the agent plans steps, performs them and verifies the outcomes.
- Run a saved workflow, inspect prior runs, configure safety and model settings, cancel active execution, and open generated reports.

During execution, the terminal displays live structured logs, current step and progress, discovered pages, actions, test results, verification status, recoveries, warnings and errors. The browser opens visibly in headed mode by default, allowing users to watch Chrome or Edge navigate, click, scroll, fill forms and execute tests in real time. Screenshots are captured automatically during page loading, around important actions, when failures occur and at final states. Captures are saved locally and included or referenced in HTML/JSON reports.
### 3.11 Reusable SDK and Application Integration
QA Bot will be designed as a reusable automation core with a documented interface. The CLI is the primary direct user interface; the SDK, REST API and MCP server support external integrations.

Integration methods:
- Python SDK for Python projects.
- REST API for language-independent application integration.
- MCP server for AI clients/agents that support MCP.
- Event/callback interface for progress and result updates.

A project can call the QA Bot SDK/API from its own UI action, service, job or workflow. QA Bot can then execute an approved automation task and return a structured result, including status, step results, errors and evidence/report references.

Example conceptual integration:

```python
result = qa_bot.run(
    task="Open the target application and complete the approved workflow",
    mode="desktop"
)

if result.status == "completed":
    display_success(result)
else:
    display_report(result.report_id)
```

This is an illustrative API, not a finalized implementation.

### 3.12 Workflow Recording, Replay and Templates
- Record supported user actions.
- Store actions and observations as a workflow.
- Edit and parameterize recorded workflows.
- Replay using fresh target discovery rather than blindly replaying stale coordinates.
- Verify replayed actions.
- Allow reusable templates and variables.
- Track workflow version and run history.

### 3.13 Visual Regression and Run Comparison
- Capture baseline screenshots/regions.
- Compare screenshots or selected regions across runs.
- Detect visual differences.
- Allow configurable comparison thresholds.
- Link visual differences to steps and reports.

Visual comparison will be supplementary and will require controls for false positives from animation, timestamps, dynamic content and scaling.

### 3.14 Analytics
- Execution success rate.
- Failure rate by category.
- Verification outcomes.
- Retry and recovery rate.
- Average and percentile execution duration.
- Engine-method usage and reliability.
- Workflow stability over time.
- Run comparison and historical trends.

### 3.15 Safety and Human-in-the-Loop
- Application and action allowlists.
- Permission checks.
- Stop/kill control.
- Step/time/action limits.
- Approval for consequential actions.
- Restricted arbitrary shell execution.
- Safe handling of credentials and sensitive content.
- Prompt-injection-resistant handling of on-screen text.
- Evidence/log redaction where possible.
- Audit trail of approvals and actions.
- Isolated test environments recommended for development and evaluation.

## 4. Proposed Architecture

1. **CLI:** Python command-line application for PowerShell and terminals; accepts URLs, scan mode, task goals and run options, and streams progress/results.
2. **Agent orchestrator:** task parsing, autonomous discovery and test generation, planning, state management, action loop and bounded recovery.
3. **Automation router:** selects the browser, native desktop or visual/input engine.
4. **Browser engine:** self-developed CDP client for Chromium with visible/headed sessions by default; no Playwright or Selenium.
5. **Desktop engine:** Windows UI Automation/pywinauto with appropriate native APIs.
6. **Input/vision fallback:** controlled mouse/keyboard input, screenshots, OCR and computer vision.
7. **LLM service:** OpenRouter integration, configurable models and structured tool/action proposals.
8. **Verification and failure services:** deterministic and visual/state checks, error classification and bounded recovery.
9. **MCP server:** exposes approved automation tools through MCP.
10. **Reusable interfaces:** Python SDK and REST API for external project integration. FastAPI is used only if needed to implement REST endpoints; local CLI operation does not depend on FastAPI.
11. **Recorder/report service:** steps, evidence, logs, local screenshot storage and HTML/JSON report generation.
12. **Database:** SQLite initially; schema designed for later migration if needed.
13. **Run event stream:** sends live events to the terminal and, when invoked through an integration, to SDK/API/MCP callers.
## 5. Proposed Technology Stack

| Component | Technology |
|---|---|
| Primary interface | Python CLI for PowerShell and terminals |
| Core runtime | Python |
| REST API | FastAPI only if required for REST/external integration |
| Browser protocol | Chrome DevTools Protocol (CDP), direct WebSocket implementation |
| Browser mode | Visible/headed Chrome or Edge by default |
| Browser automation libraries | No Playwright; no Selenium |
| Native Windows automation | Windows UI Automation / pywinauto |
| Input fallback | PyAutoGUI and/or appropriate native input APIs |
| OCR | PaddleOCR or Tesseract (evaluated) |
| Image processing | OpenCV |
| LLM provider | OpenRouter |
| MCP | Python MCP SDK |
| Database | SQLite initially |
| ORM | SQLAlchemy |
| Schema validation | Pydantic |
| Live output | Structured terminal logging; WebSocket only if required by REST integrations |
| Testing | Pytest |
| Logging | Structured Python logging |
| Reports | HTML and JSON, optional CSV |
## 6. Proposed Data Records

Initial entities:
- Automation tasks/workflows.
- Execution runs.
- Execution steps/actions.
- Verification results.
- Evidence/screenshot references.
- Logs.
- Approvals.
- Workflow versions and parameters.

Screenshots and large evidence files will be stored as files, with metadata and references stored in the database.

## 7. Initial Scope and Constraints

**Initial platform:** Windows 10/11 (interactive desktop session).  
**Browser support:** Chromium-based Chrome/Edge using CDP.  
**Browser automation libraries:** Playwright and Selenium are not used.  
**Desktop target:** Windows applications with UI Automation support; custom-rendered controls may require vision/input fallback.  
**LLM:** Configurable OpenRouter models; model availability, cost and capability will be evaluated.  
**Execution:** Initially local and controlled, with approval gates for consequential actions.  
**Cross-platform support:** Architecture may allow later expansion, but macOS/Linux support is not guaranteed in the initial version.  
**Browser coverage:** Firefox/Safari are out of scope for initial development.  
**Limitations:** Elevated/UAC screens, protected applications, inaccessible controls, custom rendering, unstable layouts, dynamic content and ambiguous visual targets may require refusal or manual intervention. The system will not claim success without verification evidence.

## 8. Evaluation Plan

We will evaluate QA Bot using controlled test workflows, including:
- Basic native application launch and interaction.
- Form entry and verification.
- Browser navigation and form workflows.
- Scrolling and off-screen target discovery.
- Dialog handling.
- Target unavailable/disabled scenarios.
- Application errors and timeouts.
- Visual-only controls.
- Workflow replay under changed layout.
- Recovery limits.
- Safety-policy refusal and approval scenarios.

Evaluation metrics:
- Task completion rate (with evidence-backed completion).
- Action success rate.
- Verification coverage.
- Failure detection accuracy.
- Recovery success rate.
- False-success rate.
- Average run duration.
- LLM/tool costs where available.
- Safety policy compliance.

## 9. Differentiation

QA Bot's proposed value is the integration of:
1. Hybrid desktop, browser and visual automation through a unified engine.
2. A browser engine developed using CDP without Playwright.
3. Evidence-based verification of action outcomes.
4. Structured failure reports linked to screenshots and step history.
5. Bounded recovery and re-planning.
6. A reusable SDK/API/MCP interface that other projects can invoke.
7. Workflow recording and verified replay.
8. Visual comparison and analytics.
9. Safety controls and human approvals.
10. Configurable LLM provider/model integration.

The CLI-first system will report live execution logs, progress, discovered pages, test results and errors directly in the terminal. Screenshots will be captured automatically, stored locally, and included or referenced in HTML/JSON reports.

The project will not claim that each individual capability is unique in the industry. The differentiator is our own implementation and integration of these capabilities into a reusable, evidence-driven automation platform operated primarily through a live CLI.


---






