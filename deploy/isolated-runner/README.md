# Runner performa terisolasi (WSL2) — jalur resmi

Folder ini berisi jalur resmi untuk membuat bukti performa bertanda tangan yang diminta
`deploy/scangrade-deploy.sh` dan `deploy/check_essay_release.py`. Runner-nya adalah sebuah
distro WSL2 khusus (`scangrade-perf`) di PC Windows milik Pak Sugeng, yang terdaftar sebagai
GitHub Actions self-hosted runner. Tidak perlu VPS.

Gerbang yang sudah ada **tidak diubah**. Laporan dari runner ini diterima oleh
`deploy/isolated_perf_verifier.py` apa adanya: skema `report.json`, tanda tangan Ed25519,
`workflow_revision` yang dipin, batas umur, jumlah sesi minimum, dan batas p95.

## Peran

| Peran | Siapa | Tugas |
|---|---|---|
| Pemilik repo dan admin | **Sugeng Riyanto** (`sugeng-riyanto`) | Menjalankan semua skrip PowerShell di bawah, membuat environment `isolated-perf`, menjadi *required reviewer*, menyetujui setiap run, memasang trust root di release host |
| Pemilik CI dan reviewer | **Dot / Instruments** | **Wajib** mereview setiap perubahan pada `.github/workflows/isolated-perf-runner.yml`, `deploy/isolated-runner/**`, dan alat ukur (`deploy/perf_gate.py`, `deploy/claims_gate.py`, `loadtest_concurrent.py`, `deploy/isolated_perf_verifier.py`) sebelum merge |

Setiap perubahan pada file alat ukur tersebut mengubah *tooling revision*. Release host akan
menolak laporan dari revisi lain sampai `policy.json` dipin ulang (langkah 6).

## Cara kerjanya

1. Workflow `isolated-perf-runner` hanya bisa dijalankan manual (`workflow_dispatch`) dari
   `main`. Ia tidak dipicu oleh PR atau fork, dan tidak memakai secret. Ia berjalan di runner
   berlabel `[self-hosted, linux, isolated-perf]` dalam environment `isolated-perf`, yang
   wajib disetujui Pak Sugeng.
2. Untuk baseline dan kandidat, masing-masing di stack baru, runner menyiapkan PostgreSQL 16
   dan Redis 7.4.7 sementara di `127.0.0.1`, lalu schema dan migrasi repo, data sintetis
   (tanpa data siswa), dan aplikasi di `127.0.0.1:8030`. Setelah itu runner menjalankan
   `perf_gate`, `claims_gate`, dan uji autosave (tulis jawaban, muat ulang, baca kembali).
3. Kode kandidat berjalan sebagai user `sgperf-app`. Aturan nftables menolak semua trafik
   keluar user itu selain loopback. Alat ukur selalu diambil dari checkout `main` yang
   tepercaya, tidak pernah dari commit yang diukur.
4. Jika semua gerbang lulus, `report.json` ditandatangani oleh helper
   `/usr/local/lib/scangrade-perf/sign-report` yang berjalan sebagai user `sgperf-signer`.
   Kunci privatnya ada di `/etc/scangrade-perf-signer/runner.key`, di luar checkout dan tidak
   bisa dibaca runner. Helper hanya mau menandatangani jika ada token OIDC GitHub yang
   membuktikan bahwa run tersebut adalah workflow ini, dari `main`, `workflow_dispatch`, di
   environment `isolated-perf`, dengan `run_id` dan revisi yang sama dengan isi laporan.
   Workflow lain di runner yang sama tidak bisa meminta tanda tangan.
5. Repo ini **publik**, sehingga PR dari fork bisa menambah workflow sendiri yang meminta label
   runner ini. Karena itu runner memasang *pre-job hook*
   (`/usr/local/lib/scangrade-perf/job-started-hook.sh`, milik root) yang menggagalkan
   setiap job sebelum langkah pertamanya, kecuali `isolated-perf-runner.yml` di `main` repo
   ini yang dijalankan lewat `workflow_dispatch`.
6. Laporan yang gagal **tidak ditandatangani** (fail closed). Artefak tetap diunggah untuk
   diagnosis.

## Langkah pemilik (semua dari PowerShell)

Buka **Windows PowerShell sebagai Administrator** (klik kanan, *Run as administrator*).
Skrip ini kompatibel dengan PowerShell 5.1 bawaan Windows maupun PowerShell 7. Perintah `gh`
memerlukan GitHub CLI (`winget install --id GitHub.cli`, lalu `gh auth login`).

### 0. Ambil repo

```powershell
winget install --id Git.Git -e        # lewati jika git sudah ada
git clone https://github.com/sugeng-riyanto/scanGrade.git C:\src\scanGrade
Set-Location C:\src\scanGrade\deploy\isolated-runner
Set-ExecutionPolicy -Scope Process Bypass
```

Jika repo sudah ada: `git -C C:\src\scanGrade pull` lalu `Set-Location` seperti di atas.

### 1. Siapkan distro dan runner

Ambil token pendaftaran runner (berlaku 1 jam):

```powershell
gh api -X POST repos/sugeng-riyanto/scanGrade/actions/runners/registration-token --jq .token | Set-Clipboard
```

Lalu jalankan:

```powershell
.\Setup-IsolatedRunner.ps1
```

Skrip ini:
- memeriksa hak admin, build Windows (minimal 19045), virtualisasi, dan WSL 2;
- mengimpor Ubuntu 24.04 resmi dari Canonical (SHA256 diverifikasi) sebagai distro
  `scangrade-perf` di `C:\WSL\scangrade-perf`;
- menulis `/etc/wsl.conf`: systemd aktif, drive Windows **tidak** di-mount, interop
  Windows **mati**, `appendWindowsPath=false`;
- menjalankan `linux/setup-distro.sh` di dalam distro (beberapa menit);
- meminta token dengan `Read-Host -AsSecureString` (tempel dengan klik kanan; tidak tampil).
  Token tidak disimpan, tidak dicatat di log atau transkrip, dan hanya dikirim lewat stdin;
- membuat kunci Ed25519 di dalam distro dan mencetak **hanya kunci publik**. Salinannya
  disimpan di `C:\WSL\scangrade-perf\runner.pub`.

Setelah selesai, kosongkan clipboard: `Set-Clipboard -Value ' '`.

Sumber daya: `.wslconfig` berlaku untuk **semua** distro WSL, jadi skrip tidak mengubahnya.
Disarankan:

```powershell
Set-Content -Path "$env:USERPROFILE\.wslconfig" -Encoding ASCII -Value "[wsl2]`nmemory=8GB`nprocessors=4`nnetworkingMode=nat"
wsl.exe --shutdown
```

(Periksa dulu isi `.wslconfig` yang lama dengan `Get-Content "$env:USERPROFILE\.wslconfig"`
jika file itu sudah ada.)

### 2. Preflight (hanya membaca, tidak mengubah apa pun)

```powershell
.\Test-IsolatedRunner.ps1
```

Semua baris harus `PASS`. Sebelum langkah 6, `policy.workflow_revision` masih `WARN`/`FAIL`,
dan itu memang diharapkan.

### 3. Pengaturan GitHub (sekali saja)

Environment `isolated-perf` dengan Pak Sugeng sebagai *required reviewer*, hanya untuk branch
`main`:

```powershell
$uid = gh api users/sugeng-riyanto --jq .id
$body = @{ reviewers = @(@{ type = 'User'; id = [int]$uid }); prevent_self_review = $false;
           deployment_branch_policy = @{ protected_branches = $false; custom_branch_policies = $true } } | ConvertTo-Json -Depth 5
$body | gh api -X PUT repos/sugeng-riyanto/scanGrade/environments/isolated-perf --input -
gh api -X POST repos/sugeng-riyanto/scanGrade/environments/isolated-perf/deployment-branch-policies -f name=main -f type=branch
```

Wajibkan persetujuan untuk workflow dari kontributor luar, dan jangan tambah kolaborator lain
yang bisa menulis ke repo:

```powershell
'{"approval_policy":"all_external_contributors"}' | gh api -X PUT repos/sugeng-riyanto/scanGrade/actions/permissions/fork-pr-contributor-approval --input -
gh api repos/sugeng-riyanto/scanGrade/collaborators --jq '.[] | .login + " " + .role_name'
```

### 4. Review dan merge PR

Dot / Instruments mereview PR ini. Merge dilakukan oleh Pak Sugeng. Tanpa review CI owner,
jangan merge.

### 5. Jalankan runner

```powershell
.\Start-IsolatedRunner.ps1 -RegisterAtLogon
```

Skrip ini menjaga distro tetap hidup (WSL mematikan distro yang menganggur). Ia menolak
menyalakan runner jika blok egress belum aktif, lalu menyalakan service runner.
`-RegisterAtLogon` membuat scheduled task agar runner otomatis menyala saat login.

### 6. Pin policy di runner dan release host (setelah merge, dan setiap kali alat ukur berubah)

```powershell
git -C C:\src\scanGrade pull
.\Set-IsolatedRunnerPolicy.ps1 -RepoPath C:\src\scanGrade
```

Skrip ini menghitung *tooling revision* dari `origin/main`, mem-pin-nya di
`/etc/scangrade-perf-runner/config.json` di dalam distro, dan menulis `policy.json` di folder
ini untuk release host. Batas bawaan: port 8030, `max_age_seconds` 86400, `min_sessions` 50,
`max_p95_ms` 4900 (lihat *Keputusan pemilik*).

Pasang trust root di release host lewat OpenSSH bawaan Windows. Ganti `<user>@<release-host>`.
Repo di release host ada di `/opt/scangrade` dan harus sudah berada di `main` yang sama.

```powershell
$rh = '<user>@<release-host>'
scp .\policy.json C:\WSL\scangrade-perf\runner.pub "${rh}:/tmp/"
ssh -t $rh 'cd /opt/scangrade && sudo bash deploy/isolated-runner/release-host/install-trust.sh --verifier deploy/isolated_perf_verifier.py --policy /tmp/policy.json --pub /tmp/runner.pub'
ssh -t $rh 'cd /opt/scangrade && sudo bash deploy/isolated-runner/release-host/install-trust.sh --verifier deploy/isolated_perf_verifier.py --policy /tmp/policy.json --pub /tmp/runner.pub --apply'
```

Perintah pertama hanya memvalidasi dan menampilkan rencana. Perintah kedua memasang ke
`/etc/scangrade/isolated-perf/`, jalur yang sama yang dibaca oleh launcher dan
`check_essay_release.py`.

### 7. Ukur satu kandidat

```powershell
$cand = git -C C:\src\scanGrade rev-parse origin/main          # atau SHA kandidat lain di main
$base = '<SHA rilis sebelumnya, 40 karakter>'
gh workflow run isolated-perf-runner.yml -R sugeng-riyanto/scanGrade --ref main -f candidate_sha=$cand -f baseline_sha=$base
Start-Sleep 5
$run = gh run list -R sugeng-riyanto/scanGrade -w isolated-perf-runner -L 1 --json databaseId --jq '.[0].databaseId'
```

Setujui run tersebut (environment `isolated-perf`):

```powershell
$envId = gh api repos/sugeng-riyanto/scanGrade/environments/isolated-perf --jq .id
"{`"environment_ids`":[$envId],`"state`":`"approved`",`"comment`":`"isolated perf $cand`"}" | gh api -X POST repos/sugeng-riyanto/scanGrade/actions/runs/$run/pending_deployments --input -
gh run watch $run -R sugeng-riyanto/scanGrade --exit-status
gh run download $run -R sugeng-riyanto/scanGrade -n "isolated-perf-$cand" -D ".\evidence-$cand"
```

Kedua SHA harus 40 karakter dan sudah ada di `main`. Satu run memakan waktu sekitar 20–40
menit, termasuk membuat virtualenv aplikasi untuk tiap requirements yang baru.

### 8. Impor bukti di release host

```powershell
scp -r ".\evidence-$cand" "${rh}:/tmp/"
ssh -t $rh "sudo bash /opt/scangrade/deploy/isolated-runner/release-host/import-evidence.sh /tmp/evidence-$cand $cand"
```

Skrip ini memeriksa `SHA256SUMS`, memverifikasi laporan dengan verifier yang **terpasang**
sebelum menaruhnya di `/var/lib/scangrade/isolated-perf/<SHA>/`, lalu menjalankan
`check_essay_release.py --candidate <SHA>`. Bukti yang ditolak tidak pernah dipasang.

## Operasional

| Keperluan | Perintah PowerShell |
|---|---|
| Cek kesehatan (hanya baca) | `.\Test-IsolatedRunner.ps1` |
| Nyalakan | `.\Start-IsolatedRunner.ps1` |
| Matikan (menolak saat job berjalan) | `.\Stop-IsolatedRunner.ps1` (paksa: `-Force`; hapus task login: `-UnregisterLogonTask`) |
| Pin ulang policy | `.\Set-IsolatedRunnerPolicy.ps1 -RepoPath C:\src\scanGrade` |
| Perbarui skrip Linux, signer atau hook setelah merge | `.\Stop-IsolatedRunner.ps1`, lalu `.\Setup-IsolatedRunner.ps1 -SkipRegister -SkipKeygen`, lalu `.\Start-IsolatedRunner.ps1` |
| Perbarui paket di distro | `wsl.exe -d scangrade-perf -u root -- apt-get update` lalu `wsl.exe -d scangrade-perf -u root -- apt-get -y upgrade` |
| Cabut runner dari GitHub | `gh api -X POST repos/sugeng-riyanto/scanGrade/actions/runners/remove-token --jq .token \| Set-Clipboard` lalu `.\Remove-IsolatedRunner.ps1` |
| Hapus semuanya (termasuk kunci) | `.\Remove-IsolatedRunner.ps1 -DeleteDistro` |

Runner Actions memperbarui dirinya sendiri. GitHub berhenti mengirim job ke runner versi lama,
jadi pembaruan otomatis sengaja tidak dimatikan.

### Rotasi kunci

Lakukan jika ada dugaan kunci bocor, PC diganti, atau distro dibuat ulang:

```powershell
wsl.exe -d scangrade-perf -u root -- bash /opt/scangrade-perf/setup/linux/keygen.sh --rotate
wsl.exe -d scangrade-perf -- cat /etc/scangrade-perf-runner/runner.pub | Set-Content -Encoding ASCII C:\WSL\scangrade-perf\runner.pub
```

Simpan kunci publik baru untuk release host, ulangi langkah 6 (pasang
`runner.pub` baru di release host), dan ukur ulang kandidat. Bukti lama yang ditandatangani
kunci lama otomatis ditolak.

## Risiko yang tersisa (disadari)

- User Windows di PC ini selalu bisa menjadi root di distro (`wsl -u root`). Artinya,
  kepercayaan pada tanda tangan sama dengan kepercayaan pada akun Windows Pak Sugeng. Lindungi
  akun itu (BitLocker, kata sandi/Windows Hello, tanpa akun admin bersama).
- Pemisahan user `sgperf` / `sgperf-app` / `sgperf-signer` dan aturan OIDC melindungi dari
  kode kandidat dan workflow lain, **bukan** dari pemilik PC.
- Hook pre-job dan signer membatasi apa yang **berjalan** dan apa yang **ditandatangani**.
  Meski begitu, sebaiknya runner hanya dinyalakan saat akan mengukur
  (`.\Start-IsolatedRunner.ps1`, lalu `.\Stop-IsolatedRunner.ps1`), sebagai lapisan tambahan.
- Helper signer dan hook dipasang dari skrip `linux/` saat setup, bukan dari checkout job.
  Setelah perubahan pada file-file itu di-merge, jalankan ulang
  `.\Setup-IsolatedRunner.ps1 -SkipRegister -SkipKeygen`, lalu Stop/Start.
- Setiap orang yang bisa menulis ke `main` bisa mengubah alat ukur. Karena itu review CI owner
  dan pin ulang policy secara sadar adalah kontrolnya. Pertahankan kolaborator seminimal
  mungkin.
- Hasil di PC rumah/kantor bukan cermin kapasitas server produksi. Batas p95 adalah batas
  regresi relatif dan batas atas yang dipublikasikan, bukan klaim kapasitas.

## Keputusan pemilik (bisa diubah, setiap perubahan lewat PR yang direview)

| Hal | Nilai sekarang | Catatan |
|---|---|---|
| Versi gevent untuk aplikasi | `gevent==26.9.0` (`APP_EXTRA_PIP`) | `gunicorn.conf.py` memakai worker gevent, tetapi gevent tidak ada di `requirements.txt` |
| `max_p95_ms` | 4900 | p95 rung yang dipublikasikan |
| `min_sessions` | 50 | sesi rung klaim |
| `max_age_seconds` | 86400 | bukti berlaku 24 jam |
| Port | 8030 | harus sama di runner dan release host |
| Konfigurasi aplikasi | `DevelopmentConfig` | di loopback, tanpa layanan eksternal |
| Uji autosave | sesi HTTP (bukan browser JS) | membuktikan tulis, muat ulang (`?restore=1`), dan baca kembali di sesi yang sama dan sesi baru |
| Auth/Storage | shim lokal (GoTrue/Storage) di atas PostgREST 12.2.3 | tidak ada trafik ke Supabase |

## Kode keluar `run_isolated_perf.py`

`0` = lulus dan ditandatangani, `1` = gerbang gagal (tidak ditandatangani), `2` = tidak bisa
berjalan (stack/infra), `3` = ditolak oleh guard (SHA bukan di main, revisi policy tidak
cocok, port terpakai, egress terbuka, kunci tidak cocok).

Runbook lengkap: [`docs/ISOLATED_PERFORMANCE_RUNNER.md`](../../docs/ISOLATED_PERFORMANCE_RUNNER.md).
