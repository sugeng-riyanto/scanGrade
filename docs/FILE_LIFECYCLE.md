# ScanGrade file lifecycle

Apply the same data-ownership rule to all supported file types; never classify by extension alone.

| File use | Keep | Dispose |
| --- | --- | --- |
| Structured import (for example a score XLSX) | Committed, scoped rows and metadata needed to audit the import | Request spool after processing. A preview is not a commit. |
| Evidence or an attachment shown later (original paper photos, exam PDFs, answer canvas) | Private original bytes plus a scoped database reference | Incomplete/unreferenced upload copies; never dispose of the original on preview or download. |
| Generated export (ZIP, spreadsheet, PDF) | Authoritative data and templates, not a named temporary export | Response stream/spool after transfer or disconnect; regenerate on request. A new export reflects the latest saved version. |

Before adding cleanup to an existing route, prove that references still resolve, regeneration contains all required data, and failure/timeout/abort cannot delete any authoritative record. Keep old files untouched unless a separate retention and recovery process establishes that they are safe to remove. Structured rows alone cannot recreate original bytes, annotations, fonts, formulas, or document metadata unless those are stored explicitly. The browser can receive a file without the user actually saving it to disk, so don't use an alleged save event as authorization to delete server-held data.

## First rollout boundary

Teacher essay review only: photo upload/replacement, AI XLSX preview and commit, and generated ZIP.
Small ZIP downloads report browser receipt. Large ZIPs use the native download manager rather than buffering in tablet memory. A failed/incomplete transfer does not alter records and can be retried. Original answer photos, scans and annotations remain available. Other import/export surfaces require their own route inventory and validation before adopting the same UI.
