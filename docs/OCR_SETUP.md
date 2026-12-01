# OCR Setup and Visual Fallback Guide (Phase 6)

## Selected OCR Engine

QA Bot uses **Tesseract OCR** via `pytesseract` + `Pillow` (`TesseractOCRProvider` in `src/qa_bot/desktop/ocr.py`).

Why Tesseract:
- Lightweight Python wrapper (`pytesseract` + `Pillow`) with no heavy deep-learning runtime (`torch`/`paddlepaddle`) required.
- Strictly optional at runtime: **Windows UI Automation (`pywinauto`) works without Tesseract installed.**
- Provides word-level bounding boxes and confidence scores (`0–100`) for screenshot-based target matching.

## Windows Installation Requirements

1. **Python packages** (installed automatically with `qa-bot` dependencies):
   - `Pillow>=10.0.0`
   - `pytesseract>=0.3.10`
2. **Tesseract-OCR Windows binary** (required only for OCR/visual text matching):
   - Recommended via `winget`:
     ```powershell
     winget install UB-Mannheim.TesseractOCR
     ```
   - Or download the official Windows installer from UB Mannheim Tesseract releases and install to:
     `C:\Program Files\Tesseract-OCR\tesseract.exe`

## Configuration

QA Bot automatically checks:
1. Explicit `desktop.tesseract_cmd` in your config file (if set),
2. `tesseract` on `PATH`,
3. Standard Windows install paths (`C:\Program Files\Tesseract-OCR\tesseract.exe`, `C:\Program Files (x86)\Tesseract-OCR\tesseract.exe`, `%LOCALAPPDATA%\Programs\Tesseract-OCR\tesseract.exe`).

You can also configure OCR thresholds in your QA Bot config:
```toml
[desktop]
ocr_enabled = true
ocr_min_confidence = 60.0
tesseract_cmd = "C:\\Program Files\\Tesseract-OCR\\tesseract.exe"
```

## Limitations and Fallback Behavior

- **Optional runtime**: If Tesseract is not installed, semantic Windows UI Automation (`WINDOWS_DESKTOP`) continues to work normally. Any OCR-only request fails cleanly with `OCRUnavailableError` and setup instructions.
- **Ambiguity & confidence**: Matches below `desktop.ocr_min_confidence` (default `60.0`) or ambiguous multi-matches are rejected rather than guessed.
- **Safety**: OCR and visual recognition **never** independently authorize consequential actions and **never** count as standalone proof that an action succeeded (`UNCERTAIN` until post-action state verification confirms a change).
