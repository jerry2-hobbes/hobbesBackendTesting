# Google Generative AI Migration Guide

## ⚠️ URGENT: Deprecation Notice

The `google-generativeai` package is **deprecated** and no longer receiving updates or bug fixes. All projects must migrate to the new `google-genai` package.

**Official Migration Guide**: https://github.com/google-gemini/deprecated-generative-ai-python/blob/main/README.md

## Current Usage

The deprecated package is currently used in:
- `backend/phone/services/presentation_service.py` (5 occurrences)

### API Calls to Migrate

| Line | Current API | Action Needed |
|------|-------------|---------------|
| 27 | `import google.generativeai as genai` | Change to `import google.genai as genai` |
| 51 | `genai.configure(api_key=...)` | Update per new SDK docs |
| 52 | `genai.GenerativeModel(...)` | Update per new SDK docs |
| 489 | `genai.upload_file(...)` | Update per new SDK docs |
| 593 | `genai.delete_file(...)` | Update per new SDK docs |

## Migration Steps

### 1. Install New Package

```bash
# In your Docker container or venv
pip install google-genai

# Update pyproject.toml
# Replace: "google-generativeai>=0.8.0"
# With: "google-genai>=0.1.0"
```

### 2. Update Imports

```python
# OLD (deprecated)
import google.generativeai as genai

# NEW
import google.genai as genai
```

### 3. Test API Changes

The new SDK may have different:
- Initialization patterns
- Method signatures  
- Response formats
- Error handling

**Review the official migration guide before changing production code.**

### 4. Update Code

After reviewing the migration guide, update [presentation_service.py](phone/services/presentation_service.py):

1. Change import statement
2. Update `genai.configure()` if syntax changed
3. Update `genai.GenerativeModel()` initialization
4. Update `genai.upload_file()` and `genai.delete_file()` calls
5. Update any response handling if format changed

### 5. Test Thoroughly

Test all presentation-related functionality:
- ✅ Upload PPTX files
- ✅ Upload PDF files  
- ✅ Slide extraction
- ✅ Gemini Vision analysis
- ✅ File upload to Gemini
- ✅ File cleanup after processing

## Priority

**High Priority** - The package is officially end-of-life. While it still works now, it will not receive security updates or bug fixes.

## Current Status

- ☐ Review official migration guide
- ☐ Test new package API compatibility
- ☐ Update presentation_service.py
- ☐ Update pyproject.toml
- ☐ Test in development environment
- ☐ Deploy to production

## Notes

- The deprecation warning appears in Docker logs but does not break functionality
- No user-facing impact until migration is complete
- Debugpy warnings (`/usr/local/bin/python: No module named debugpy`) are unrelated and only affect development debugging
