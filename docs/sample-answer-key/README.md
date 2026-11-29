# Sample Answer Key Preview

Responsive HTML sample for Physics Grade 11 answer key.

## Important
This sample uses the original PDF from **Sekolah Harapan Bangsa** only as an example.

In production (scangrade):
- Each school uploads its own original exam PDF.
- The system extracts the banner/header, diagrams, and questions from **that school's PDF**.
- Header table layout (Nama / Kelas / Mata Pelajaran / Hari-Tanggal / Waktu + Score/100 / Teacher’s Sign / Parent’s Sign) is preserved.
- Answer keys are placed under the corresponding question parts.
- Math is rendered properly (KaTeX in HTML, superscripts in PDF/DOCX).
- Output formats: PDF, DOCX, HTML (new tab preview), XLSX, MD, QMD.

There is no hardcoded school branding. The original PDF of each school is the source of truth.

## RBAC Compliance
- Accessible only via authenticated `/teacher/exams/<id>/answer-keys` route.
- Guru: own exams only (`teacher_id` match).
- Admin sekolah: own school only.
- Principal / vice_principal: read-only school scope.
- Murid: no access.
- Public share link (if enabled) must use a separate revocable token, not the private dashboard.

## Files
- `index.html` — sample preview (responsive, KaTeX, header table).

Open the HTML in a browser for the live-style preview.
